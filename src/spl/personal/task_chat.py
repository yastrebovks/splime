"""Conversation controller. Proposals are inert until an owner command is accepted."""
from copy import deepcopy
import json

from .agent_process import schema, BINDING_SCHEMA
from .database import encode
from .local_python.service import PythonFailure
from .process_graph import binding, named, empty_graph
from .task_discovery import discover
from . import task_requirements, task_conditions, task_drafts
from .validation import digest, validate, new_id
from .workload_limits import current

RULES = """Plan the owner's task in SPLIME Personal through tools only. Do not run code, grant permissions or claim results.
When facts affecting the result are unresolved, call ask_user first. Ask the next unresolved decision. Use each reply before asking a different question.
Use plain paragraphs. No bilingual glosses or translations of your own labels. Keep source identifiers verbatim.
Ask about actual evidence of observation eligibility at the requested horizon when a matching flag is missing.
Ask about eligible observations, time horizons, units, aggregation, zero denominators, cut-off dates, missing data
and evaluation splits when relevant. Never equate nonempty values or a different horizon with proven eligibility.
Use confirmed answers. Search find_operations before recommending an operation. Use exact keys and declared ports.
When ready call plan_task with all requested computations and deliverables, including separate training when requested.
A missing operation is a valid discussion step: use recommendation "" and describe its intended inputs and result.
Do not add administrative steps. Never invent operations. Never ask the owner to search. A preview is not the full file.
Use one source per parameter. An attached file uses {"field":"file1"}. A literal column uses {"value":"column_name"}.
For an earlier stage use step with its id and a declared output. Never combine sources or use a column as a file ID.
Do not put private paths, media IDs, rows, permissions or code in constants. Do not silently replace fields.
For analytical work include requirements with deliverables, columns by file ID, population, horizon, units,
aggregation (formula, as-of date and zero case), exclusions, split, missing and group_rule as applicable.
Use role train for a separate model-building step and report for reporting. Never use an excluded field as a filter.
Columns must map each file ID to a list of exact strings, never include a field the owner says to ignore.
State the complete aggregation formula explicitly, with numerator, denominator, date and zero rule.
On revision update affected conditions and related computation and output stages together.
Keep stable IDs, answers, corrections and unaffected choices. Repair only reported defects. No prose outside tools."""
TEXT = {'type':'string','minLength':1,'maxLength':512}
STEP = {'type':'object','additionalProperties':False,
        'properties':{'id':{'type':'string','pattern':'^[A-Za-z_][A-Za-z0-9_]{0,47}$'},'goal':TEXT,'expected':TEXT,
                      'recommendation':{'type':'string','description':'Exact search key or empty string for a gap.'},
                      'bindings':{'type':'object','additionalProperties':BINDING_SCHEMA},
                      'condition_refs':{'type':'array','items':task_conditions.NAME,'uniqueItems':True,'maxItems':32},'depends':{'type':'array','items':task_conditions.NAME,'uniqueItems':True,'maxItems':16},'period':TEXT,'units':TEXT,'purpose':TEXT,'output':TEXT,'role':task_requirements.ROLE,'capability':{'type':'string','enum':[*task_requirements.ROLE['enum'],'options']} },
        'required':['id','goal','expected','recommendation','bindings']}
PLAN = schema('plan_task','Submit the complete ordered proposed plan for review. No execution.',
              {'title':TEXT,'parameters':task_conditions.PARAMETERS,'requirements':task_requirements.CONDITIONS,'steps':{'type':'array','minItems':1,'maxItems':16,'items':STEP}},['title','steps'])
REVISE = schema('revise_task','Set a new title or edit changed stages only. Keep all other stages and bindings.',
        {'title':TEXT,'parameters':task_conditions.PARAMETERS,'requirements':task_requirements.CONDITIONS,'changes':{'type':'array','maxItems':16,
                    'items':{**STEP,'minProperties':2,'required':['id']}}},[])
SEARCH = schema('find_operations','Search safe local descriptions. Use an empty query to browse. No execution.',
                {'query':{'type':'string','maxLength':160},'offset':{'type':'integer','minimum':0}},['query'])


def error(message, code='task_changed'):
    raise PythonFailure(code,409,message)


def initial(service):
    limits = current(service)
    return {'task_mode':True,'allow_remote_tools':False,
            'turn_budget':{k:min(limits[k],v) for k,v in dict(steps=12,tool_calls=12,tokens=131072,
                          seconds=900,depth=1,fanout=1).items()},
            'task':{'id':new_id(),'revision':0,'phase':'new','edition':0,'files':[],'history':[],
                    'decisions':[],'runs':[],'receipts':{}}}


def pinned(agents, context):
    from .agents import QUESTION_TOOL, checked_tools
    model = context['model']
    remote = context['backend']=='remote'
    revision = model if remote else agents.service.local_ai.profile(model)['revision']
    definition = dict(name='SPLIME', instructions=RULES, tools=[], delegates=[], ask_user=True,
                      model_profile=model, budgets=context['budgets'],repair_attempts=1,
                      max_output_tokens=current(agents.service)['output_tokens'])
    if remote:
        definition['model_settings'] = dict(context_tokens=context['settings']['context_tokens'],run_on='auto',gpu_layers=None)
    tools = [SEARCH, PLAN, QUESTION_TOOL]
    if context.get('previous_plan'):
        tools.append(REVISE)
        definition['instructions']+='\nFor corrections CALL revise_task with only the changed stages, by existing id. Use title alone for renames. selected_tools records owner decisions by step ID, separate from recommendations. Provide only the modified bindings. To replace an operation include its key as recommendation and all of its inputs. Do not reply in prose or Markdown. Use plan_task for structural changes only.'
    if context.get('authoring'):
        from .task_creation import configure
        tools = configure(agents,definition,context['authoring'])
    checked_tools(tools,limits=current(agents.service))
    return dict(id=context['conversation_id'], version=1, task_mode=True, model_revision=revision,
                definition=definition, schemas=deepcopy(tools), catalog_digest=agents.service.local_ai.digest,
                agent_ref={'conversation_id':context['conversation_id']})


def owner_choices(task):
    # Further edits can arrive while a proposal is still under review.
    # Carry prior decisions as history only, never as permission to run.
    if (task.get('history') and task.get('accepted')!=task['edition']
            and 'studio_revision' not in task):
        return retained_choices(task,task.get('pending_review') or task['history'][-1])
    choices=dict(task.get('choices',{}))
    if task.get('replacing'):
        pending=task['replacing']
        choices[pending['id']]=pending['prior']
    return choices


def history_entry(task):
    return deepcopy(dict(edition=task['edition'],files=task.get('draft_files',task['files']),policy=task.get('policy',{}),plan=task['plan'],choices=owner_choices(task),edit_log=task.get('edit_log',[]),
                         suggestions=task.get('suggestions',{}),run_id=task.get('run_id'),conditions=task.get('conditions',[])))


def prepare(service, saved, context, prompt, authoring=None, *, retry=False):
    task = saved['task']
    from_phase=task['phase']
    remaining=task.pop('input_remainder',None)
    if remaining:prompt=remaining
    if task['phase'] in ('running','paused','cancelling','unknown','starting','outcome_unknown'):
        error('Stop or finish the current run first. Your draft is kept.')
    if task.get('plan') and not authoring:
        from .task_projection import recover
        recover(task)
        if not retry:remember(task)
    task.pop('edit_notice',None)
    if task.get('plan') and not retry and not authoring:task['edit_request']=prompt
    task['dialogue']=deepcopy(context.get('dialogue'))
    message = saved['messages'][-2]
    if not retry and not authoring and message.get('attachments'):
        from .task_inputs import roles
        if task.get('plan'):
            refs=roles(message)
            context['references']=[dict(name=f['name'],size=f['size'],role=f['role']) for f in refs]
            if task.get('pending_patch'):task['input_candidates']=refs
        else:
            task['files']=[dict(field='file'+str(i+1),name=f['name'],ref=f['ref']) for i,f in enumerate(roles(message))]
            message['attachment_roles']={ref:'input' for ref in message['attachments']}
    from .task_inputs import working
    inputs=deepcopy(working(task)) if task.get('plan') else task['files']
    if not authoring and (not retry or prompt):
        if not task.get('requests') and task.get('goal'):
            task['requests']=[dict(text=task['goal'],edition=0,step=None)]
        task.setdefault('requests',[]).append(dict(text=prompt,message=message.get('id'),edition=task['edition'],step=message.get('edit_step') or ((stage(task) or {}).get('id') if task.get('plan') else None)))
    if task.get('plan') and not authoring and not retry:
        task.setdefault('edit_source',dict(message=message.get('id'),remainder=prompt))
    if not task.get('goal'):
        task['goal'] = prompt
    if task.get('policy'):context['prior_policy']=deepcopy(task['policy'])
    context.update(parameters=deepcopy(task.get('conditions',[])),edition=task['edition'])
    task.update(phase='planning',revision=task['revision']+1)
    context['task_mode'] = True
    context['has_task_answers'] = bool(task.get('answers'))
    if task.get('plan') and not authoring:
        context['previous_plan']=deepcopy(task['plan'])
        from .task_projection import helper_sources
        context['helper_sources']=helper_sources(task)
        if 'studio_revision' in task:
            context['studio_draft']=True
    context['task_files'] = [f['field'] for f in inputs]
    data = {'goal':task['goal'],'inputs':[{k:f[k] for k in ('field','name')} for f in inputs],
            'previous_plan':task.get('plan'),'results':task.get('summary'),
            'selected_tools':[dict(step_id=sid,**{k:v[k] for k in ('key','name','kind','version','inputs','outputs') if k in v})
                              for sid,v in owner_choices(task).items()],
            'answers':[{k:v[k] for k in ('question','text')} for v in task.get('answers',[])],
            'corrections':[v['text'] for v in task.get('requests',[])[1:None if retry else -1]]}
    if message.get('edit_step'):data['requested_step_id']=message['edit_step']
    if retry:
        data['validation']=task.get('rejected',{})
        prompt='Plan again using all saved requirements, including the latest corrections. Repair the rejected draft if available. Do not repeat resolved questions.'
    from .chat_file_context import stream_view
    for original, entry in zip(inputs,data['inputs']):
        scope = ('chat',saved['id'])
        info = service.media.metadata(original['ref'],scope)
        with service.media.opened(original['ref'],scope) as (stream,_):
            entry['preview']=stream_view(stream,info,entry['name'],max(1024,6144//len(inputs))) or {'kind':'metadata_only'}
        entry['bytes']=info['bytes']
        original['bytes']=info['bytes']
        preview=entry['preview']
        entry['column_names']=[c['name'] for c in preview.get('columns',[]) if isinstance(c,dict) and 'name' in c]
        from .process_inputs import inspect_header,table_format
        original.pop('header',None)
        if table_format(info):
            try:
                _,header=inspect_header(service,original['ref'],original.get('source',{}).get('options',{}),scope=scope)
            except PythonFailure as exc:
                if exc.code not in ('process_header_unverified','process_file_contract'):raise
            else:
                if len(encode(header).encode())<=16384:
                    original['header']=header
                    entry['column_names']=header['columns']
        if preview.get('kind')=='table':
            from .task_semantics import sample
            entry['ranges']=sample(preview)
            original['sample']=dict(field=entry['field'],sheet=preview.get('selected_sheet'),
                                    version=digest(original['ref']),ranges=entry['ranges'])
            entry['version']=original['sample']['version']
            # Planning and repairs only need column metadata. Do not replay raw rows.
            preview.pop('rows',None)
            preview['notice']='Column metadata only. No row values. The full source is available to approved computations.'
            preview['complete']=False
        original['preview']={k:preview[k] for k in ('kind','selected_sheet','sampled_rows','complete','notice','issues','projection') if k in preview}
        if original.get('source'):
            entry['source_options']=original['source']['options']
    task_requirements.prepare(task,data,context)
    if task.get('pending_patch') and not authoring:
        context['pending_patch']=deepcopy(task['pending_patch'])
        context['input_edit']=bool(message.get('attachments') and not task['pending_patch']['remainder'])
        context['edited_plan'],context['edited_conditions']=task_drafts.apply(task,task['pending_patch']['edits'])
        data['previous_plan']=context['edited_plan']
        context['previous_plan']=context['edited_plan']
        context['parameters']=context['edited_conditions']
    if context['backend']=='remote':
        # The planning channel has no file upload privilege. Exclude previews,
        # paths, value ranges, file handles and attachment identities.
        context['attachment_metadata']={}
        for entry in data['inputs']:
            meta=dict(field=entry['field'],column_names=entry['column_names'],
                      preview={'kind':entry['preview']['kind']})
            entry.clear()
            entry.update(meta)
    if not authoring:
        if context['backend']=='local':
            from .task_protocol import mode
            context['planning_mode']=mode(service.local_ai.profile(context['model']))
        else:
            provider=service.chats._provider(context['provider_id'])
            structured=provider.get('planning')=='json' or task.get('plan')
            context['planning_mode']='schema' if structured else 'required'
        if context['planning_mode']=='schema':
            from .task_outline import data as outline_data
            context['outline']=outline_data(dict(task,plan=context.get('previous_plan'),conditions=context['parameters']),data['inputs'])
            if context.get('pending_patch'):
                context['outline']['corrections'][-1]=context['pending_patch']['remainder']
            context.update(history=[],history_lengths=[])
    if not authoring and task.get('plan'):
        from .task_turn import prepare as prepare_turn
        request=task.get('edit_request',prompt)
        if retry and task.get('requests'):
            latest=task['requests'][-1]
            request=latest['text']
            message=dict(id=latest.get('message'))
        prepare_turn(task,context,request,message,from_phase)
        if retry and context.get('interpret') and task.get('checkpoint'):
            count=task['checkpoint']['answers']
            saved_answers=task.get('answers',[])[count:]
            if saved_answers:
                turn=context['interpret']
                turn['answer_count']=count
                from .task_turn import answer as answer_turn
                for answered in saved_answers:
                    answer_turn({'chat_context':context},answered,answered['text'])
    if authoring:
        from .chat_settings import defaults
        model=authoring['model']
        context.update(authoring=authoring,history=[],history_lengths=[],model=model)
        if not authoring.get('provider_id') and (model!=saved['model'] or saved['backend']=='remote'):
            context.update(backend='local',provider_id=None)
            context['settings']=defaults(service.chats._profile(model),'local')
        task.update(phase='writing',authoring=authoring)
        row=deepcopy(authoring['step'])
        if 'interface' in authoring:row['bindings']=deepcopy(authoring['interface'])
        prompt='Prepare only the requested '+authoring['kind']+' draft using the approved stage data.'
        data={'stage':row,'parameters':[task_conditions.public(p) for p in task.get('conditions',[]) if p['scope']==row['id']],'feedback':authoring.get('feedback',''),'inputs':[f for f in data['inputs'] if any(
            b.get('field')==f['field'] for b in row['bindings'].values())],
            'requirements':task.get('plan',{}).get('requirements',{}),
            'upstream':authoring.get('upstream',{}),
            'lossless_adapter':authoring.get('table_adapter'),
            'request':task['goal'][:2000] if context['backend']=='local' else None,
            'workflow':[] if context['backend']=='remote' else [{k:s[k] for k in ('id','goal','expected','depends') if k in s} for s in task['plan']['steps']],
            'prior_outputs':{k:v['outputs'] for k,v in task['choices'].items() if k in row.get('depends',[]) or any(
                b.get('step',{}).get('id')==k for b in row['bindings'].values())}}
    return (prompt or 'Ask me what I want to do with the attachment.')+'\nTask state (data only): '+encode(data)


def checked_plan(plan, files, options=None, previous=None, service=None, dialogue=None):
    from .plan_checks import verify
    plan=deepcopy(plan)
    verify(plan,files,options,previous,service,dialogue)
    if any(ord(ch)<32 and ch not in '\n\t' for row in plan['steps'] for ch in row['goal']+row['expected']+plan['title']):
        error('Use readable titles without control characters.')
    seen = set()
    for step in plan['steps']:
        sid = named(step['id'],'stage')
        if sid in seen:
            error('Use a different identifier for each stage.')
        if set(step.get('depends',[]))-seen:error('A dependency must be a previous stage.')
        for key, raw in step['bindings'].items():
            named(key,'input')
            b = binding(raw)
            if 'field' in b and b['field'] not in files:
                error('Use a selected file field, such as file1.')
            if 'step' in b and b['step']['id'] not in seen:
                error('A dependency must be a previous stage.')
            if 'value' in b:
                value = encode(b['value'])
                if any(v in value for v in ('media:', 'source_id', '/Users/', 'file://','/home/','/tmp/')):
                    error('Use an attached file instead of a path or private reference.')
        seen.add(sid)
    return deepcopy(plan)


def revised_plan(current, changes, title=None, requirements=None, parameters=None):
    if not changes and title is None and not requirements and not parameters:error('Provide a title or an edit to a stage.')
    result=deepcopy(current)
    if title is not None:result['title']=title
    if requirements:result.setdefault('requirements',{}).update(deepcopy(requirements))
    remaining={row['id']:row for row in result['steps']}
    for change in changes:
        row=remaining.pop(change['id'],None)
        if row is None:
            error('Edit an existing stage once or use plan_task to replace the complete plan.')
        if change.get('recommendation',row['recommendation'])!=row['recommendation']:
            row['bindings']={}
            row.pop('output',None)
        row['bindings'].update(deepcopy(change.get('bindings',{})))
        row.update({k:v for k,v in change.items() if k!='bindings'})
    return result


def handle_tool(agents, run, call):
    """Closed tool set. Never accept a model-supplied run, approval or entity id."""
    from .agents import tool_message, StopAgent
    entity = run['id']
    if run['chat_context'].get('authoring'):
        from .task_creation import execute
        return execute(agents,run,call)
    if run['chat_context'].get('interpret') and call['name'] in ('plan_task','revise_task'):
        from .agents import StopAgent
        raise StopAgent('failed','A structured interpretation is required before editing the draft.')
    args = call['arguments']
    agents._reserve(entity,tool_calls=1)
    run = agents._check(entity)
    if call['name']=='find_operations':
        query = args['query']
        page = discover(agents.service,{'goal':query},0,offset=args.get('offset',0),limit=6)
        items=[{k:item[k] for k in ('key','kind','name','version','inputs','required','outputs','available','effects','task') if k in item}
               for item in page['items']]
        if page['proof']:
            run.setdefault('task_options',{}).update({v['key']:v for v in page['items']})
            agents._update(entity,task_options=run['task_options'])
        status=page['status'] if query.strip() or not page['proof'] else 'browse'
        view = {'items':items,'count':page['count'],'more':page['has_more'],'status':status,'is_error':page['status']=='incomplete'}
        agents._event(entity,'task_search',count=page['count'],status=status)
    else:
        try:
            if call['name']=='revise_task':
                params=args.get('parameters')
                args=revised_plan(run['chat_context']['previous_plan'],args.get('changes',[]),args.get('title'),args.get('requirements'),params)
                if params is not None:args['parameters']=params
                elif args.get('parameters') and args.get('requirements',{}).get('group_rule'):
                    args['parameters']=[p for p in args['parameters'] if p['id']!='group_rule']
            if run['chat_context'].get('edited_plan'):
                edited=run['chat_context']['edited_plan']
                from .task_intent import verify_proposal
                verify_proposal(run['chat_context'],args)
                if run['chat_context'].get('input_edit') and args['steps']!=edited['steps']:
                    task_conditions.conflict()
                args['parameters']=deepcopy(edited['parameters'])+[p for p in args.get('parameters',[])
                                       if p['id'] not in {e['id'] for e in edited['parameters']}]
                if 'group_rule' in edited.get('requirements',{}):
                    args.setdefault('requirements',{})['group_rule']=edited['requirements']['group_rule']
            if 'outline' in run['chat_context'] and args.get('requirements'):
                from .task_semantics import project
                policy,repairs=project(args,run['chat_context']['outline'],run['dialogue']['response_language'])
                from .task_patch import verify_delta
                ctx=run['chat_context']
                guards=verify_delta(ctx.get('previous_plan'),args,ctx['outline'])
                policy['outputs']={**ctx.get('prior_policy',{}).get('outputs',{}),**guards}
                policy['outputs']={k:v for k,v in policy['outputs'].items() if any(r['id']==k for r in args['steps'])}
                from .task_semantics import verify
                verify(args,policy)
                agents._update(entity,task_policy=policy)
                for sid,kind in repairs:agents._event(entity,'plan_grounded',stage=sid,reason=kind)
            from .task_projection import update_helpers
            update_helpers(run['chat_context'],args)
            records=task_conditions.propose(args,run['chat_context'],run.get('dialogue'))
            options=dict(run.get('task_options',{}))
            for row in args['steps']:
                key=row['recommendation']
                if key and key not in options:
                    verified=discover(agents.service,{'goal':row['goal'],'recommendation':key},0,exact=key)
                    if verified['proof']:
                        options.update({i['key']:i for i in verified['items'] if key in (i['key'],i['name'])})
            # A title-only revision can use a neutral localized title if the provider
            # returned prose in the wrong language. Preserve the accepted step graph.
            previous=run['chat_context'].get('previous_plan')
            if previous and args.get('steps')==previous['steps'] and args.get('title')!=previous['title']:
                from .dialogue import accepts
                lang=run.get('dialogue') or {}
                if lang.get('response_language') and not lang.get('output_scope') and not accepts(args['title'],lang,'title'):
                    label={'en':'Updated plan','ru':'Обновлённый план','de':'Aktualisierter Plan','es':'Plan actualizado',
                           'fr':'Plan actualisé','it':'Piano aggiornato','pt':'Plano atualizado','uk':'Оновлений план',
                           'zh':'更新计划','ja':'更新した計画'}[lang['response_language']]
                    args['title']=label+' · '+str(run['chat_context'].get('edition',0)+1)
            plan = checked_plan(args,run['chat_context']['task_files'],options,run['chat_context'].get('previous_plan'),agents.service,run.get('dialogue'))
            task_requirements.verify(plan,run['chat_context'],run.get('dialogue'))
            suggestions={row['id']:options[row['recommendation']]['name'] for row in plan['steps']
                         if row['recommendation'] in options}
        except PythonFailure as exc:
            from .plan_checks import diagnostic,reject
            view=reject(agents,run,diagnostic(exc,args))
        else:
            from .task_review import begin
            if begin(agents,run,plan,records,suggestions):return True
            agents._update(entity,task_conditions=records,task_plan=plan,task_suggestions=suggestions,phase='answer',state='succeeded',end_confirmed=True,answer=plan['title'])
            return True
    run = agents._check(entity)
    run['messages'].append(tool_message(call,view))
    run['tool_index'] += 1
    agents._save(run)
    return False


def same_data(left,right):
    # JSON object order is immaterial. Lists and literal types are significant:
    # Python considers True, 1 and 1.0 equal, but they are different tool inputs.
    return json.dumps(left,sort_keys=True,allow_nan=False)==json.dumps(right,sort_keys=True,allow_nan=False)


def remember(task):
    task_drafts.begin(task)


def finish_turn(service, saved, run):
    task = saved['task']
    task.pop('input_candidates',None)
    if run.get('chat_context',{}).get('interpret'):
        from .task_turn import finish
        if not finish(task,run):return
    elif run.get('state')=='succeeded':task.pop('turn_answer',None)
    if task['phase']=='writing':
        if run.get('task_draft'):
            task.update(phase='draft',draft=run['task_draft'])
        else:
            task.update(phase='choose')
    elif run.get('task_plan') and run['state']=='succeeded':
        task.pop('rejected',None)
        plan=run['task_plan']
        prior=history_entry(task) if task.get('plan') else None
        if prior:task['history'].append(prior)
        task_drafts.stage(task,prior,plan,run.get('task_conditions',[]))
        task['recommendations']=deepcopy(run.get('recommendations',task.get('recommendations',[]) if not run.get('id') else []))
        if run.get('task_policy'):task['policy']=deepcopy(run['task_policy'])
        if task.get('policy'):
            policy=task['policy']
            if 'outputs' in policy:
                policy['outputs']={k:v for k,v in policy['outputs'].items() if any(s['id']==k for s in plan['steps'])}
            policy['stages']={s['id']:dict(inputs=s.get('depends',[]),operation=s.get('capability',s.get('role')),
                                          facts=policy.get('answers',[])) for s in plan['steps']}
        task.pop('edit_notice',None)
        old_steps=prior['plan']['steps'] if prior else []
        same_steps=same_data(old_steps,plan['steps']) and (not prior or same_data(plan.get('requirements'),prior['plan'].get('requirements')))
        task['edited_steps']=[row['id'] for i,row in enumerate(plan['steps'])
                              if i>=len(old_steps) or not same_data(old_steps[i],row)]
        # During review the committed files are immutable. Mark the proposed
        # change as well, so a simultaneous rename cannot reuse old results.
        if 'draft_files' in task:
            task['files_changed']=bool(task.get('total_change',{}).get('inputs'))
        task['title_only']=bool(same_steps and prior['plan']['title']!=plan['title'] and not task.get('files_changed'))
        task.pop('summary',None)
        task.pop('save_form',None)
        task.pop('changes',None)
        task.pop('launch_error',None)
        task.pop('validation_error',None)
        task.pop('validation_code',None)
        task.pop('replacing',None)
        task.pop('authoring',None)
        task.pop('pending_choices',None)
        task.pop('choice_issue',None)
        task.update(plan=plan,phase='review',edition=task['edition']+1,choices={},searches={},
                    suggestions=run.get('task_suggestions',{}))
        if 'studio_revision' in task:
            # A chat plan is a projection, never a replacement Studio graph.
            # Approval will revalidate each of these exact choices again.
            task['choices']=prior['choices'] if same_steps else retained_choices(task,prior)
            if same_steps:task['suggestions']=prior['suggestions']
            from .task_process import studio_draft
            try:
                studio_draft(service,task)
            except PythonFailure as exc:
                task.update(validation_code=exc.code,validation_error=exc.public_message,title_only=False)
    else:
        task['phase']='clarify'
        if task.get('plan') and task.get('pending_review'):
            task['unresolved']=dict(reason='generation',text=(task.get('requests') or [{}])[-1].get('text',''))
        if run.get('plan_diagnostic'):task['rejected']=deepcopy(run['plan_diagnostic'])
    task['revision'] += 1


def context_for(service,task,step):
    from .task_lineage import input_format
    fields={f['field']:{'id':f['field'],'type':'file','value_schema':{'type':'string'},'task_format':input_format(f)} for f in task['files']}
    sources={b['step']['id'] for b in step['bindings'].values() if 'step' in b}|set(step.get('depends',[]))
    previous={sid:service.processes._describe(op) for sid,op in task['choices'].items() if sid in sources}
    if 'depends' in step or task.get('conditions'):
        step={**step,'parameters':task.get('conditions',[]),'requested_output':task.get('policy',{}).get('outputs',{}).get(step['id'])}
    from .task_lineage import reviewing_replacement
    prior=task['history'][-1].get('plan') if task.get('history') else None
    replacing=bool(task.get('replacing')) or reviewing_replacement(task['plan'],step,prior)
    large=any(f.get('bytes',0)>=262144 and f.get('header') for f in task['files'])
    tabular=any(input_format(f) in ('table','workbook') for f in task['files'])
    return dict(step,_stream=large,_preserve=tabular and task.get('policy',{}).get('preserve_population'),_reselect=replacing,_sole=len(task['plan']['steps'])==1,_prior=bool(previous)),fields,previous


def lookup(service, task, step, *, query=None,offset=0,policy=None,refresh=False):
    need = {k:step[k] for k in ('goal','recommendation','units','period','purpose') if k in step}
    if step.get('output'):need['outputs']=[step['output']]
    prior=task['searches'].get(step['id'],{})
    revision=digest([task['id'],task['edition'],step,[f['field'] for f in task['files']],
                     {sid:op['key'] for sid,op in task['choices'].items()}])
    from .task_discovery import PROOF_VERSION
    legacy=bool(prior and (prior.get('proof_version')!=PROOF_VERSION or prior.get('legacy_review')))
    if legacy:
        prior={}
    page=discover(service,need,revision,stage=context_for(service,task,step),query=query,
                    offset=offset,known=prior.get('known',[]),policy=policy,
                    prior_snapshot=prior.get('info_snapshot'),prior_evidence={k:v for k,v in prior.get('evidence',{}).items()
                        if not (refresh and v.get('review'))},
                    prior_count=prior.get('count') if prior.get('query')==query else None)
    if legacy and not refresh:
        page.update(review_required=True,legacy_review=True,proof=None,status='incomplete')
    return page


def browse_page(service,task,step,previous,body):
    offset=body.get('offset',0)
    if type(offset) is not int or offset<0:
        error('Invalid search offset.')
    if 'navigation' not in body:
        # The legacy command explicitly browses a string (including '').
        query=body.get('query','')
        if not isinstance(query,str) or len(query)>160:
            error('Enter a shorter search.')
        if previous.get('query')!=query:offset=0
        return lookup(service,task,step,query=query,offset=offset)

    direction=body['navigation']
    if (direction not in ('auto','next','previous') or 'query' in body or 'offset' in body
            or not previous.get('proof') or previous.get('stale') or body.get('proof')!=previous['proof']):
        error('Review the displayed search results.','task_search_stale')
    current=current_page(service,task,step)
    if current['proof']!=previous['proof']:
        current['stale']=True
        return current
    if direction=='auto':
        return lookup(service,task,step,policy=previous.get('policy',1))
    start=current['offset']
    if direction=='next':
        if not current['has_more']:error('There is no next page.')
        offset=start+len(current['items'])
    else:
        if not start:error('There is no previous page.')
        offset=max(0,start-8)
    return lookup(service,task,step,query=current.get('query'),offset=offset,policy=previous.get('policy',1))


def current_page(service,task,step):
    prior=task['searches'][step['id']]
    return lookup(service,task,step,query=prior.get('query'),offset=prior.get('offset',0),
                  policy=prior.get('policy',1))


def downstream(task,sid):
    changed={sid}
    for row in task['plan']['steps']:
        if changed.intersection(row.get('depends',[])) or any(b.get('step',{}).get('id') in changed for b in row['bindings'].values()):
            changed.add(row['id'])
    return sorted(changed-{sid})


def retained_choices(task,prior):
    """An echoed suggestion is not a request to replace an owner's selection."""
    previous={s['id']:s for s in prior.get('plan',{}).get('steps',())}
    retained={}
    for row in task['plan']['steps']:
        sid=row['id']
        old=previous.get(sid)
        choice=prior.get('choices',{}).get(sid)
        if not old or not choice:continue
        if row.get('recommendation') not in (old.get('recommendation'),choice['key']):continue
        before=prior.get('policy',{}).get('outputs',{}).get(sid,{})
        after=task.get('policy',{}).get('outputs',{}).get(sid,{})
        scoped=bool(after.get('selection') and before.get('method') and
                    all(before.get(k)==after.get(k) for k in ('method','fields','inputs','file','destination')) and
                    old.get('bindings')==row.get('bindings'))
        from .task_controls import retain_helper
        if retain_helper(prior,task,old,row,choice):
            retained[sid]=choice
            continue
        if any(old.get(k)!=row.get(k) for k in (('purpose','period','units','output') if scoped else
                ('goal','expected','purpose','period','units','output'))):continue
        retained[sid]=choice
    return retained


def valid_choice(service,task,row,item):
    """Validate the exact selected version, independently of recommendation rank."""
    from .task_discovery import binding_issues,project
    from .task_creation import check_delegate
    from .model_catalog import ModelError
    try:
        operation=service.processes._describe(item)
        current=project(service,operation)
        from .task_ports import supports_output
        if not supports_output(operation,task.get('policy',{}).get('outputs',{}).get(row['id'])):return False
        if operation['kind']=='text' and current['key']!=item['key']:
            # A Studio text operation is keyed with its actual input ports.
            current=project(service,service.processes._describe({**item,'bindings':row['bindings']}))
        if not current['available'] or current['key']!=item['key'] or current.get('version')!=item.get('version'):
            return False
        if operation['kind']=='agent':check_delegate(operation['definition_identity'])
        if operation['kind']=='text':
            operation=service.processes._describe({**item,'bindings':row['bindings']})
        from .task_ports import verify
        from .task_conditions import identity
        if any(p['scope']==row['id'] and not task_conditions.complete(p) for p in task.get('conditions',[])):return False
        verify(task.get('conditions',[]),dict(id=row['id'],**identity(operation)),operation)
        return not binding_issues(operation,*context_for(service,task,row))
    except PythonFailure as exc:
        if exc.status not in (403,404,409,422):raise
        return False
    except ModelError:
        return False


def restore_choices(service,task):
    # A compatible downstream choice may only be verified after the owner
    # selects its new producer. Pending entries never authorize execution.
    pending=task.get('pending_choices')
    if not pending:return
    for row in task['plan']['steps']:
        sid=row['id']
        if sid not in pending:continue
        if any(b['step']['id'] not in task['choices'] for b in row['bindings'].values() if 'step' in b):continue
        item=pending.pop(sid)
        if valid_choice(service,task,row,item):
            task['choices'][sid]=deepcopy(item)
        else:
            task.setdefault('choice_issue',{})[sid]=item['name']
    if not pending:task.pop('pending_choices',None)


def defer_dependents(task,sid):
    for key in downstream(task,sid):
        task['searches'].pop(key,None)
        if key in task['choices']:
            task.setdefault('pending_choices',{})[key]=task['choices'].pop(key)


def stage(task):
    wanted=task.get('replacing',{}).get('id')
    return next((s for s in task['plan']['steps'] if s['id'] not in task['choices']
                 and (not wanted or wanted==s['id'])),None)


def choose(service,task):
    replacing=task.get('replacing')
    if replacing and replacing['id'] in task['choices']:
        task.pop('replacing')
        if 'studio_revision' in task and replacing['prior']['key']!=task['choices'][replacing['id']]['key']:
            task.setdefault('studio_overrides',[]).append(replacing['id'])
        defer_dependents(task,replacing['id'])
    restore_choices(service,task)
    for key in task['choices']:task.get('choice_issue',{}).pop(key,None)
    step = stage(task)
    if not step:
        task['phase']='ready'
        from .task_process import preview
        try:
            preview(service,task)
            task.pop('parameter_conflict',None)
            task.pop('validation_error',None)
            task.pop('validation_code',None)
        except PythonFailure as exc:
            task.update(validation_error=exc.public_message,validation_code=exc.code,title_only=False)
            if exc.code=='task_parameter_conflict':task['parameter_conflict']=exc.details
        return
    task['phase']='choose'
    task['searches'][step['id']]=lookup(service,task,step)


def graph_for(service,task):
    from .task_semantics import verify_wording
    verify_wording(task['plan'],task.get('policy',{}))
    if task.get('policy'):
        from .task_semantics import verify
        verify(task['plan'],task['policy'])
    graph = empty_graph()
    used = set()
    for row in task['plan']['steps']:
        item = task['choices'][row['id']]
        step = {k:item[k] for k in ('entity','profile','task','kind','version') if k in item}
        op = service.processes._describe(step)
        if not op['available'] or op['version']!=item.get('version'):
            error('This version needs approval. Review it before continuing.')
        step.update(id=row['id'],bindings=deepcopy(row['bindings']))
        if step['kind']=='text':
            from .task_handoff import helper_template
            helper_template(task,row,step)
        if step['kind']=='function' and not op.get('side_effects',True) and not op.get('model_access'):
            step['reuse']='pure'
        graph['steps'].append(step)
        used.update(b['field'] for b in step['bindings'].values() if 'field' in b)
        port = row.get('output') or next(iter(op['outputs']))
        if port not in op['outputs'] or not op['outputs'][port]:
            error('Choose a typed output for '+row['goal']+'. Update the plan in chat.')
        graph['outputs'][row['id']]={'schema':op['outputs'][port],'binding':{'step':{'id':row['id'],'output':port}}}
    graph['fields']=[{'id':f['field'],'type':'file','label':f['field'],'required':True,'value_schema':{'type':'string'}}
                     for f in task['files'] if f['field'] in used]
    for field in graph['fields']:
        contract=task.get('file_contracts',{}).get(field['id'])
        if contract:field['file_contract']=deepcopy(contract)
    task_requirements.attach(task,graph)
    task_conditions.attach(task,graph)
    plan = service.processes._plan(graph)
    for op in plan['operations'].values():
        if op['kind']=='agent':
            from .task_creation import check_delegate
            check_delegate(op['definition_identity'])
    return graph


def reconcile(service,task):
    launch=task['launch']
    run=service.processes.accepted_run(task['process_id'],launch)
    if run:
        accepted(task,run)
    elif 'launch_protocol' not in task:
        # Older chats wrote starting even when this immutable version
        # could never have passed the required minimum budget.
        try:
            service.processes.snapshot(task['process_id'],launch)
        except PythonFailure as exc:
            if exc.code in ('process_call_budget','process_token_budget'):
                from .task_process import refusal
                refusal(task,exc)
    return task['phase']!='starting'


def accepted(task,run):
    task.pop('return_phase',None)
    task.pop('launch_error',None)
    task.pop('files_changed',None)
    task.pop('save_form',None)
    task.update(run_id=run['id'],phase='running',summary=[],run_error=None)
    task['runs'].append({'id':run['id'],'process_id':task['process_id'],'version':task['version'],'edition':task['edition'],
                         'parameters':[{k:p[k] for k in ('id','value','selector') if k in p} for p in task.get('conditions',[])],
                         'input_ids':{f['field']:digest(f['ref']) for f in task['files']},
                         'files':[f['name'] for f in task['files']]})


def excerpt(value):
    # Results owns rendering and downloads. Retain only a bounded preview in Chat.
    if isinstance(value,dict):
        view=value.get('$splime_view')
        if isinstance(view,dict) and isinstance(view.get('title'),str):
            if view.get('type') in ('markdown','text') and isinstance(value.get('data'),str):
                return value['data'][:900]
            return view['title'][:200]
        simple=[k+' · '+str(v)[:120] for k,v in value.items()
                if v is not None and not isinstance(v,(list,dict)) and not str(v).startswith('media:')]
        if simple:
            return '\n'.join(simple[:10])[:900]
    if isinstance(value,str):
        return '' if value.startswith('media:') else value[:900]
    from .result_presentation import Preview
    return json.dumps(Preview(900).value(value),ensure_ascii=False)[:900]


def refresh(chats,saved):
    task = saved['task']
    task_drafts.recover(chats.service,task)
    if task['phase']=='starting' and task.get('launch') and reconcile(chats.service,task):
        task['revision']+=1
        chats._save(saved)
    if task['phase']=='succeeded' and not task.get('published') and 'save_form' not in task:
        # Older completed conversations predate the compact save projection.
        from .task_process import save_form
        run=chats.service.processes.run(task['run_id'])
        if run['end_confirmed'] and run['state']=='succeeded':task['save_form']=save_form(run)
    if task['phase'] not in ('running','cancelling','paused'):
        return
    run = chats.service.processes.run(task['run_id'])
    if task['phase']=='paused' and run['state']=='paused':return
    summary = []
    for step in run['steps']:
        row = {k:step.get(k) for k in ('id','state','child_id','error','end_confirmed','reused_from','error_code','comparison')}
        spec=next(s for s in run['snapshot']['config']['steps'] if s['id']==row['id'])
        if row.get('error_code')=='task_output_mismatch' and spec.get('kind')=='text' and step.get('chat_id'):
            row['review_chat']=step['chat_id']
        if row['state']=='queued' and step.get('chat_id') and spec.get('kind')=='text':
            row['queue_chat']=step['chat_id']
            if 'memory_estimate_unknown' in (step.get('queue_reason') or ''):row['queue_memory']=True
        row['parameters']={k:b.get('value',run['snapshot']['inputs'].get(b.get('field')))
                           for k,b in spec.get('bindings',{}).items() if 'value' in b or
                           any(f['id']==b.get('field') and f['type'] not in ('file','files') for f in run['snapshot']['graph']['fields'])}
        if row['end_confirmed'] and row['state'] in ('succeeded','reused'):
            value = step.get('result')
            row['excerpt']=excerpt(value)
        summary.append(row)
    if run['end_confirmed'] or run['state'] in ('unknown','outcome_unknown','paused'):
        task.update(phase=run['state'],revision=task['revision']+1,review_count=run.get('review_count'),run_error=run.get('error'))
    if run['end_confirmed'] and run['state']=='succeeded' and not task.get('published'):
        from .task_process import save_form
        task['save_form']=save_form(run)
    if task.get('summary')!=summary or task['phase'] not in ('running','cancelling'):
        task['summary']=summary
        chats._save(saved)


def command(chats,entity,body):
    chats.service.local_python._mutation()
    if not isinstance(body,dict):
        error('Select an action.')
    key = body.get('operation_id')
    validate('personal_id',key)
    with chats.lock:
        saved = chats._read(entity)
        task = saved.get('task')
        if not task:
            error('Start a task conversation first.')
        if key in task['receipts']:
            if task['receipts'][key]!=digest(body):
                error('This command has already been used for a different decision.')
            return chats.get(entity)
        # A stop can race the acknowledgement. Before acceptance it closes
        # the ready revision. Afterwards it may stop only that exact run.
        stopping=False
        if 'cancel_for' in body:
            target=body['cancel_for']
            validate('personal_id',target)
            stopping=(task.get('run_decision')==target and target in task['receipts']
                      and task['phase'] in ('running','paused'))
            before=task['phase']=='ready' and target not in task['receipts']
            if body.get('action')!='cancel' or body.get('task_id')!=task['id'] or not (before or stopping):
                error('This launch can no longer be stopped.','task_revision_changed')
        if saved['active'] or (not stopping and body.get('revision')!=task['revision']):
            error('The task changed. Refresh to review the latest decision.','task_revision_changed')
        service = chats.service
        task_drafts.recover(service,task)
        if (body.get('task_id',task['id'])!=task['id'] or body.get('edition',task['edition'])!=task['edition']
                or body.get('base',task.get('accepted'))!=task.get('accepted')):error('Review the latest plan.','task_revision_changed')
        from .task_controls import check_ports
        action = body.get('action')
        prior_choices={k:v.get('key') for k,v in task.get('choices',{}).items()}
        if task.get('unresolved') and action in ('approve','run','save','pin','repeat','parameter','subset'):
            error('Resolve the pending change before approval.','task_edit_unresolved')
        phase = task['phase']
        if action=='new' and phase in ('saved','clarify','cancelled','succeeded','failed','review','choose','ready'):
            previous=task
            for k in ('output_language','output_scope'):saved.get('dialogue',{}).pop(k,None)
            fresh=initial(service)
            task=fresh['task']
            task.update(draft_scope=task['id'],revision=previous['revision'],archives=[*previous.get('archives',[]),
                        {k:v for k,v in previous.items() if k not in ('archives','receipts','searches','operations')}],
                        receipts=previous['receipts'])
            saved.update(fresh)
            for name in ('workspace','agent_context_semantic_memory','agent_context_semantic_model','agent_context_semantic_attempt'):
                saved.pop(name,None)
        elif action=='source' and phase in ('saved','clarify','cancelled','succeeded','failed','review','choose','ready'):
            f=next((f for f in task['files'] if f['field']==body.get('field')),None)
            if not f or f.get('source'):
                error('Choose a current attachment.')
            ref=service.media.bind(f['ref'],('chat',saved['id']),('owner',service.store.owner_id),preserve_filename=True)
            source=service.sources.save(dict(operation_id=key,kind='file',media_ref=ref,
                          name=body.get('name') or f['name'][:240],options=body.get('options',{})))
            f['source']={k:source.get(k) for k in ('id','revision','name','options')}
        elif action=='switch' and phase=='clarify' and saved['backend']=='local':
            from .task_recovery import project,select
            if 'replan' not in (project(chats,saved) or {}).get('actions',[]):error('Check the previous attempt.')
            select(chats,saved,body)
        elif action=='replan' and phase=='clarify':
            from .task_recovery import replan
            return replan(chats,saved,body)
        elif action=='select_input' and task.get('unresolved',{}).get('reason')=='input_slot':
            from .task_inputs import propose
            item=next((f for f in task['unresolved']['items'] if f['ref']==body.get('ref')),None)
            if not item:error('Review the input.','task_revision_changed')
            if not propose(service,saved,body.get('field'),item):
                from .task_recovery import attempt
                return attempt(chats,saved,body)
        elif action=='replace_input' and phase=='clarify':
            from .task_recovery import replace_input
            replace_input(chats,saved,body)
        elif action=='studio' and 'process_id' in task and (phase in ('saved','succeeded','failed','cancelled','review','ready')
                or phase=='choose' and 'studio_revision' in task):
            from .task_process import import_draft
            import_draft(service,task)
        elif action=='subset' and phase=='choose' and task.get('accepted')==task['edition'] and not task['choices']:
            plan,records=task_conditions.subset(task,body)
            remember(task)
            task_drafts.scope(task,task,plan)
            finish_turn(service,saved,dict(state='succeeded',task_plan=plan,task_conditions=records))
        elif action=='parameter' and phase in ('review','choose','ready','saved','succeeded'):
            plan,records=task_conditions.edit(task,body)
            if 'consumers' in body.get('patch',{}):
                from .task_ports import verify
                from .task_conditions import identity
                for link in body['patch']['consumers']:
                    sid=link['step']
                    if sid not in task['choices']:task_conditions.conflict(body['parameter'])
                    op=service.processes._describe(task['choices'][sid])
                    verify(records,dict(id=sid,**identity(op)),op,selected=[link['input']],record=True)
            if not task_conditions.changes(plan,task.get('conditions',[]),records)['items']:
                task['edit_notice']='unchanged'
                task['receipts'][key]=digest(body)
                task['revision']+=1
                chats._save(saved)
                return chats.get(entity)
            remember(task)
            task['edit_source']=dict(edits=[dict(parameter=body['parameter'],basis='form',fragment=str(body['patch'].get('value','')))])
            if body['parameter']=='group_rule':
                task.setdefault('requests',[dict(text=task['goal'],edition=0,step=None)]).append(
                    dict(text=plan['requirements']['group_rule'],edition=task['edition'],step=None))
            finish_turn(service,saved,dict(state='succeeded',task_plan=plan,task_conditions=records,
                                           task_suggestions=task.get('suggestions',{})))
        elif action in ('undo','discard') and phase in ('review','clarify') and task.get('pending_review'):
            task_drafts.undo(task,action=='discard')
            saved['dialogue']=deepcopy(task['dialogue'])
        elif action=='decline' and phase=='review' and task.get('recommendations'):
            suggestions=task['recommendations']
            task['recommendations']=[s for s in suggestions if s['id']!=body.get('key')]
            if len(suggestions)==len(task['recommendations']):error('Review a current suggestion.')
        elif action=='withdraw' and task.get('unresolved'):
            task.pop('edit_source',None)
            task.pop('unresolved')
            task.pop('pending_patch',None)
            if task.get('checkpoint'):
                checkpoint=task.pop('checkpoint')
                task_drafts.rewind_messages(task,checkpoint)
                if not task.get('undo'):
                    task_drafts.undo(task,True)
                else:
                    for k in task_drafts.META:task.pop(k,None)
                    task.update(checkpoint['meta'])
                    task['phase']='review'
        elif action=='resolve' and task.get('unresolved'):
            pending=task['unresolved']
            if body.get('parameter') not in pending.get('options',[]):error('Choose a current condition.')
            from .task_intent import command
            target=next(p for p in task['conditions'] if p['id']==body['parameter'])
            edit=command(task,target,pending['text'],pending['value'],basis='clarification')
            plan,records=task_conditions.edit(task,edit,internal=True)
            task['edit_source']=dict(message=pending.get('message'),edits=[edit])
            remember(task)
            task.setdefault('requests',[]).append(dict(text=pending['text'],edition=task['edition'],step=None))
            finish_turn(service,saved,dict(state='succeeded',task_plan=plan,task_conditions=records))
        elif action=='restore_plan' and task.get('selection') and phase in ('choose','review','ready','saved','succeeded'):
            remember(task)
            plan,records=task_drafts.restore(task)
            finish_turn(service,saved,dict(state='succeeded',task_plan=plan,task_conditions=records))
        elif action=='approve' and phase=='review':
            if task.get('validation_code') in ('task_studio_edit','process_conflict'):
                error(task['validation_error'],task['validation_code'])
            if task.get('policy'):
                from .task_semantics import verify
                verify(task['plan'],task['policy'])
            from .task_inputs import approve
            approve(service,saved)
            baseline=task.pop('pending_review',None)
            if baseline and baseline.get('accepted')!=task.get('accepted'):error('The approved version changed.','task_revision_changed')
            task.pop('checkpoint',None)
            task.pop('undo',None)
            task.pop('parameter_conflict',None)
            for record in task.get('conditions',[]):record['status']='accepted'
            task['accepted']=task['edition']
            prior=baseline or (task['history'][-1] if task['history'] else {})
            if 'studio_revision' in task:
                # The reviewed Studio graph, including its exact operations,
                # supersedes the earlier chat graph.
                task['pending_choices']=task['choices']
            else:
                task['pending_choices']=retained_choices(task,prior)
            task['choices']={}
            choose(service,task)
        elif action=='restore_helpers' and phase in ('choose','ready'):
            from .task_controls import restore
            restored=restore(service,saved,body)
        elif action=='reselect' and phase in ('choose','ready'):
            sid=body.get('key')
            if task.get('replacing') or not isinstance(sid,str) or sid not in task['choices']:
                error('Choose a previously selected step.')
            task['replacing']=dict(id=sid,prior=task['choices'].pop(sid),affected=downstream(task,sid))
            task.pop('launch_error',None)
            choose(service,task)
        elif action in ('use','refresh','browse') and phase=='choose':
            step=stage(task)
            sid=step['id']
            previous=task['searches'][sid]
            if action=='browse':
                page=browse_page(service,task,step,previous,body)
            elif action=='refresh':
                page=lookup(service,task,step,query=previous.get('query'),offset=previous.get('offset',0),refresh=True)
            else:
                page=current_page(service,task,step)
            task['searches'][sid]=page
            if action=='use':
                from .task_discovery import offered
                shown=offered(previous,body.get('key'))
                choice=offered(page,body.get('key'))
                if not page['proof'] or previous['proof']!=page['proof']:
                    page['stale']=True
                    if previous.get('info_snapshot')!=page.get('info_snapshot'):
                        page['description_changed']=True
                    if shown and not choice and page['proof']:
                        page['unavailable_choice']=shown['name']
                elif shown is None or choice is None:
                    error('Choose an available operation with compatible inputs and outputs.','task_operation_incompatible')
                else:
                    check_ports(service,task,step,choice['outputs'])
                    if 'depends' in step or choice.get('sources'):
                        from .task_outline import connect
                        connect(task,step,choice,body.get('sources',{}))
                    from .task_ports import bind
                    bind(task,step,service.processes._describe(choice),body.get('sources',{}))
                    if not valid_choice(service,task,step,choice):error('Check the selected inputs.')
                    task['choices'][sid]=choice
                    choose(service,task)
        elif action=='helper' and phase=='choose' and saved['backend']=='local':
            from .task_discovery import project
            row=stage(task)
            profile=body.get('model')
            item=project(service,service.processes.describe('text',profile=profile,version=body.get('model_revision')))
            if not item['available'] or item['version']!=body.get('model_revision'):
                error('Choose a ready model for this stage.')
            from .task_handoff import inputs,fail,require_text_only
            require_text_only(task,body.get('feedback'))
            bindings=inputs(task,row,text=True)
            if task['files'] and not bindings and row.get('role') in ('prepare','compute','compare','train','evaluate','chart','report'):
                fail(task,'Read the file in a separate step before choosing a text helper.',
                     'Помощнику нужен текст. Сначала выберите функцию чтения файла.')
            if 'field' in {key for binding in bindings.values() for key in binding} or 'task' in bindings and 'step' in bindings['task']:
                error('Select a text instruction and text outputs. Read files in a separate step first.')
            from .task_projection import helper_instruction
            # An explicit reset always derives from the selected stage. Legacy
            # clients that omit the choice keep their existing binding.
            mode=body.get('instruction_mode')
            feedback=body.get('feedback')
            if mode=='stage' and not feedback:
                prompt=helper_instruction(row,task['plan'])
            elif mode=='replace' and isinstance(feedback,str) and feedback.strip():
                prompt=feedback
            elif mode is None:
                prompt=feedback or bindings.get('task',{}).get('value') or helper_instruction(row,task['plan'])
            else:
                error('Choose the stage instruction or enter a replacement.')
            if not isinstance(prompt,str) or len(prompt)>2000:
                error('Provide an instruction up to 2,000 characters.')
            params={k:v for k,v in bindings.items() if 'step' in v}
            params['task']={'value':prompt}
            if any(k!='task' and 'value' in v for k,v in bindings.items()):
                error('Move fixed parameters into the instruction before choosing a temporary helper.')
            check_ports(service,task,row,item['outputs'])
            candidate=dict(row,bindings=params,output='text',recommendation=item['key'])
            if not valid_choice(service,task,candidate,item):
                fail(task,'Check the helper input and the preceding output type.',
                     'Проверьте вход помощника и тип результата предыдущего этапа.')
            row.update(candidate)
            task['choices'][row['id']]=item
            choose(service,task)
        elif action=='create' and phase=='choose':
            from .task_creation import request
            if body.get('kind')=='function':
                check_ports(service,task,stage(task),{'result','json_text'})
            grant=request(service,saved,body)
            from .task_recovery import attempt
            if grant.get('export_adapter') or (grant.get('table_adapter') and not grant.get('feedback','').strip()):
                from .task_creation import adapter_draft
                adapter_draft(service,task,grant,key)
            else:return attempt(chats,saved,body,grant)
        elif action=='approve_agent' and phase=='draft' and task['draft']['kind']=='agent':
            from .task_creation import connect
            agent=service.agents.approval(task['draft']['id'],{'operation_id':key,'definition_digest':body.get('definition_digest')})
            connect(service,task,agent['id'])
        elif action=='connect' and phase=='draft':
            from .task_creation import connect
            connect(service,task,body.get('entity'))
        elif action=='back' and phase in ('draft','ready','choose'):
            task.pop('draft',None)
            task.pop('launch_error',None)
            if phase=='choose' and task.get('replacing'):
                replace=task.pop('replacing')
                task.setdefault('pending_choices',{})[replace['id']]=replace['prior']
                defer_dependents(task,replace['id'])
            elif phase=='ready' and task['choices']:
                sid=task['plan']['steps'][-1]['id']
                task['replacing']=dict(id=sid,prior=task['choices'].pop(sid),affected=downstream(task,sid))
            choose(service,task)
        elif action=='run' and phase=='ready':
            if task.get('accepted')!=task['edition'] or task.get('replacing') or task.get('pending_review'):
                error('Review the plan before starting.','task_revision_changed')
            if task.get('validation_code') in ('task_studio_edit','process_conflict'):
                error(task['validation_error'],task['validation_code'])
            from .task_process import start
            start(service,saved,key,body)
        elif action=='continue' and phase=='paused':
            service.processes.continue_review(task['run_id'],task['review_count'])
            task['phase']='running'
        elif action=='retry' and phase in ('failed','recovery_required','cancelled') and task.get('run_id'):
            service.processes.retry(task['run_id'],dict(operation_id=key))
            task['run_decision']=key
            task['phase']='running'
        elif action=='save' and phase=='succeeded' and not task.get('published'):
            from .task_process import save
            save(service,saved,key,body)
        elif action=='observer' and phase in ('saved','succeeded') and task.get('published') and saved['backend']=='local':
            from .task_process import observer
            observer(service,task,key,body)
        elif action in ('pin','repeat') and phase in ('succeeded','saved','failed','cancelled') and task.get('published'):
            if action=='pin':
                from .home_actions import home
                home(service,dict(operation_id=key,expected_revision=home(service)['revision'],action='pin_process',
                                  process_id=task['process_id'],version=task['published']['version']))
                task['published']['pinned']=True
            else:
                from .task_process import repeat
                repeat(service,saved,key,body)
        elif (action=='resume' and phase=='ready' and
              task.get('launch_error',{}).get('code')=='process_launch_closed'):
            service.processes.verify_closed_launch(task['process_id'],task['closed_launches'][-1])
        elif action=='resume' and phase=='starting' and task.get('launch_protocol')!=3:
            # Published repeats can have transient inputs. Preserve them until
            # the owner explicitly discards this attempt. Legacy checks stay read-only.
            reconcile(service,task)
        elif (phase=='starting' and ((action=='close_launch' and task.get('launch_protocol')==2)
                                    or (action=='resume' and task.get('launch_protocol')==3))):
            # For a reviewed plan, resolve the request under the start lock.
            # An accepted run wins. Otherwise fence the old key before returning
            # to the approved plan. Only a new explicit Run may dispatch it.
            run=service.processes.close_unaccepted_launch(task['process_id'],task['launch'])
            if run:
                accepted(task,run)
            else:
                task.setdefault('closed_launches',[]).append(task.pop('launch')['operation_id'])
                task.pop('launch_protocol')
                task['phase']=task.pop('return_phase','ready')
                task['launch_error']=dict(code='process_launch_closed')
        elif (action=='cancel' and phase in ('running','paused')) or (action=='edit' and phase=='paused'):
            service.processes.cancel(task['run_id'])
            task['phase']='cancelling'
        elif action=='cancel' and phase not in ('unknown','starting','cancelling','outcome_unknown'):
            task['phase']='cancelled'
        else:
            error('This action is no longer available. Review the current stage.')
        task['revision']+=1
        decision={'action':action,'edition':task['edition'],'key':body.get('key')}
        if action=='restore_helpers':decision['positions']=restored
        if action in ('use','helper','connect','approve_agent') and saved.get('task') is task:
            selected=next((k for k,v in task.get('choices',{}).items()
                           if k not in prior_choices or prior_choices[k]!=v['key']),None)
            if selected:decision['step']=selected
        task['decisions'].append(decision)
        task['receipts'][key]=digest(body)
        chats._save(saved)
        return chats.get(entity)
