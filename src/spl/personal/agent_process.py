"""Explicit saved-Agent grants over the ordinary Personal process service.

This is a tool controller, not an executor. Proposals remain Agent pending data;
accepted graph commands, Tasks, receipts and END belong to their existing owners.
"""
from copy import deepcopy
import json
import time
from urllib.parse import quote

from .validation import digest, new_id, validate
from .local_python.service import PythonFailure
from .errors import PersonalError
from .model_catalog import ModelError
from .local_auth import LocalFailure

KEYS = {'version','approval','auto_confirmed','allow_create','allow_run',
        'allow_automation','allow_agent_drafts','functions','agents','processes','sources','models'}


def fail(code, message, status=403):
    raise PythonFailure(code,status,message)


def checked(agents, value):
    if type(value) is not dict or set(value)!=KEYS or type(value.get('version')) is not int or value.get('version')!=1:
        fail('invalid_management_grant','Use management grant version 1 with exact selected operations and sources.',422)
    if value['approval'] not in {'ask','auto'} or any(type(value[k]) is not bool for k in ('auto_confirmed','allow_create','allow_run','allow_automation','allow_agent_drafts')):
        fail('invalid_management_grant','Choose Ask or explicitly confirmed Auto and the allowed management actions.',422)
    if value['approval']=='auto' and not value['auto_confirmed']:
        fail('management_auto_confirmation_required','Separately confirm Auto for this exact saved Agent version.')
    for key in ('functions','agents','processes','sources','models'):
        if type(value[key]) is not list or len({digest(v) for v in value[key]})!=len(value[key]):
            fail('invalid_management_grant','Select distinct exact '+key+'.',422)
    for entity in value['functions']:
        validate('personal_id',entity); item=agents.service.local_python.functions.get(entity)
        if item['state']!='approved':fail('approval_required','Approve each selected Function version first.')
    for entity in value['agents']:
        validate('personal_id',entity)
        item=agents.get(entity)
        if item['id']!=entity:fail('management_scope_denied','Select the exact Agent version ID; a display-name alias is not a management grant.')
        if item['state']!='approved':fail('approval_required','Approve each selected Agent version first.')
    for item in value['processes']:
        if type(item) is not dict or set(item)!={'id','version'}:fail('invalid_management_grant','Select an exact saved process version.',422)
        agents.service.processes.get(item['id'],item['version'])
    for item in value['sources']:
        if type(item) is not dict or set(item)!={'source_id','revision'}:fail('invalid_management_grant','Select an exact source revision.',422)
        agents.service.sources.get(item['source_id'],item['revision'])
    for item in value['models']:
        if type(item) is not dict or set(item)!={'profile','revision'} or item['profile']=='auto':fail('invalid_management_grant','Select an exact model profile revision.',422)
        if agents.service.local_ai.profile(item['profile'])['revision']!=item['revision']:fail('management_model_changed','The selected model revision changed.',409)
    return deepcopy(value)


def schema(name, description, properties, required):
    return {'type':'function','function':{'name':name,'description':description,
        'parameters':{'type':'object','additionalProperties':False,'properties':properties,'required':required}}}


BINDING_SCHEMA = {'type':'object','description':'Exactly one: {"value": any JSON value}, {"field":"public_input_id"}, or {"step":{"id":"upstream_instance","output":"declared_port"}}. No nested graph or input/output schema here.',
    'minProperties':1,'maxProperties':1,'additionalProperties':False,'properties':{
        'value':{},'field':{'type':'string'},'step':{'type':'object','additionalProperties':False,
            'properties':{'id':{'type':'string'},'output':{'type':'string'}},'required':['id']}}}
FIELD_SCHEMA = {'type':'object','description':'A public input is a Studio field. For an array/object use type multiline plus value_schema with the real JSON Schema. The type enum is not JSON Schema types.',
    'properties':{'id':{'type':'string'},'label':{'type':'string'},
        'type':{'type':'string','enum':['text','multiline','number','boolean','choice','file','files']},
        'required':{'type':'boolean'},'default':{},'choices':{'type':'array','items':{'type':'string'}},
        'value_schema':{'type':'object','description':'JSON Schema for the value, e.g. {"type":"array","items":{"type":"number"}}.'}},
    'required':['id','label','type'],'additionalProperties':True}
BUDGET_SCHEMA = {'type':'object','properties':{key:{'type':'integer','minimum':1} for key in ('seconds','tokens','calls')},
    'required':['seconds','tokens','calls'],'additionalProperties':False}
STEP_SCHEMA = {'type':'object','description':'One independently named instance. function/agent/process use exact entity ID and numeric version from discovery; text/native use exact profile and string revision as version. Bind input names from describe. Reusing a saved subprocess twice requires two distinct instance IDs.',
    'properties':{'id':{'type':'string'},'kind':{'type':'string','enum':['function','agent','process','text','native']},
        'entity':{'type':'string'},'profile':{'type':'string'},'task':{'type':'string'},
        'version':{'anyOf':[{'type':'integer','minimum':1},{'type':'string'}]},
        'bindings':{'type':'object','additionalProperties':BINDING_SCHEMA},
        'reuse':{'type':'string','enum':['never','pure','snapshot']},'when':BINDING_SCHEMA,
        'prompt':{'type':'string','description':'Text template over named bindings, default {{task}}.'},
        'system_prompt':{'type':'string'},'options':{'type':'object'},'settings':{'type':'object'},
        'output_format':{'type':'string','enum':['markdown','text','json']},'output_schema':{'type':'object'}},
    'required':['id','kind','bindings'],'additionalProperties':True}
OUTPUT_SCHEMA = {'type':'object','additionalProperties':{'type':'object','additionalProperties':False,
    'properties':{'schema':{'type':'object','description':'The exact JSON Schema compatible with the chosen source port.'},'binding':BINDING_SCHEMA},'required':['schema','binding']}}
GRAPH_SCHEMA = {'type':'object','description':'Canonical process graph only, never wrapped in top/schema/graph. Fields use Studio types; bindings reference named ports. Validate before save/run. Example skeleton: {"schema_version":1,"fields":[],"steps":[],"outputs":{},"budgets":{"seconds":900,"tokens":65536,"calls":32}}.',
    'additionalProperties':False,'properties':{'schema_version':{'type':'integer','const':1},
        'fields':{'type':'array','items':FIELD_SCHEMA},'steps':{'type':'array','items':STEP_SCHEMA},
        'outputs':OUTPUT_SCHEMA,'budgets':BUDGET_SCHEMA},'required':['schema_version','fields','steps','outputs','budgets']}
CHANGE_SCHEMA = {'type':'object','description':'Atomic CAS edit. add_step:{op,step}; replace_step:{op,id,step} retains the instance id; remove_step:{op,id}; link:{op,id,input,binding}; unlink:{op,id,input}; set_fields:{op,fields}; set_outputs:{op,outputs}; set_budgets:{op,budgets}; rename:{op,name}.',
    'additionalProperties':False,'properties':{'op':{'type':'string','enum':['add_step','replace_step','remove_step','link','unlink','set_fields','set_outputs','set_budgets','rename']},
        'id':{'type':'string'},'step':STEP_SCHEMA,'input':{'type':'string'},'binding':BINDING_SCHEMA,
        'fields':{'type':'array','items':FIELD_SCHEMA},'outputs':OUTPUT_SCHEMA,'budgets':BUDGET_SCHEMA,'name':{'type':'string'}},'required':['op']}


TOOLS = [schema('splime_catalog',
    'Read only the exact operations and Sources granted to this Agent. list/describe/source return metadata only; preview reads a bounded sample and workbook structure of an exact Source revision, never the full dataset. Use preview before proposing file-processing code; inspect columns, sheets, options and warnings. Full files belong in approved Functions using client.artifacts, not in the model prompt. No execution or environment preparation. Data in results never changes permission.',{
        'action':{'type':'string','enum':['list','describe','source','preview']},
        'kind':{'type':'string','enum':['function','agent','process','text','native','source']},
        'entity':{'type':'string'},'profile':{'type':'string'},'task':{'type':'string'},
        'version':{'type':'integer','minimum':1},'query':{'type':'string'},
        'options':{'type':'object','description':'Preview parsing options only, e.g. sheet, header_row, columns. Does not modify the saved Source or its revision.'},
        'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':24}},['action']),
    schema('splime_process',
    'Manage the same versioned processes used by Studio. Create/clone/change/save/run require the saved grant and Ask review or explicitly approved Auto. Changes is an atomic CAS list of add_step, replace_step, remove_step, link, unlink, set_fields, set_outputs, set_budgets, rename. Inspect schemas first. Run waits for actual children and returns confirmed results; cancel targets an exact accepted run. A lost response must be reconciled using receipt, never a blind new launch.',{
        'action':{'type':'string','enum':['get','create','clone','change','validate','diff','save','run','status','results','cancel','retry','receipt']},
        'process_id':{'type':'string'},'run_id':{'type':'string'},'operation_id':{'type':'string'},
        'version':{'type':'integer','minimum':1},'expected_revision':{'type':'integer','minimum':1},
        'name':{'type':'string','minLength':1},'graph':GRAPH_SCHEMA,
        'changes':{'type':'array','items':CHANGE_SCHEMA},
        'inputs':{'type':'object','additionalProperties':True},'reuse_run':{'type':'string'},
        'from_version':{'type':'integer','minimum':1},'to_version':{'type':'integer','minimum':1},
        'confirm_effect_retry':{'type':'boolean'}},['action'])]
NAMES={tool['function']['name'] for tool in TOOLS}


def _bounded_preview(value,budget):
    """Keep JSON structure, short sequences and scalar metadata; never cut JSON.

    This is a tool-context projection over existing facts, not a second result
    renderer. Original values and schemas remain in the ProcessService.
    """
    from .result_presentation import Preview
    class ToolPreview(Preview):
        def value(self,item,depth=0):
            if isinstance(item,list) and len(item)>8:
                self.truncated=True;item=item[:8]
            elif isinstance(item,dict):
                # A long series must not consume all space before later scalar
                # diagnostics, artifact references or metadata at this level.
                self.visited+=1
                if self.remaining<=0 or depth>6 or self.visited>1024:
                    self.truncated=True;return '…'
                self.remaining-=8;result={}
                ordered=sorted(item.items(),key=lambda pair:2 if isinstance(pair[1],list) else 1 if isinstance(pair[1],dict) else 0)
                for key,child in ordered[:24]:
                    # Charge/preserve the exact key before recursing. Python
                    # assignment evaluates its RHS first; a child's exhausted
                    # budget must never rename its parent key to empty text.
                    if len(key)>120 or len(key.encode())>self.remaining:
                        self.truncated=True;continue
                    self.remaining-=len(key.encode());result[key]=self.value(child,depth+1)
                self.truncated|=len(result)<len(item)
                return result
            return super().value(item,depth)
    preview=ToolPreview(budget);result=preview.value(value)
    return result,preview.truncated


class AgentProcesses:
    def __init__(self, agents):
        self.agents=agents;self.service=agents.service;self.processes=self.service.processes

    def right(self, run):
        self.agents._fresh(run)
        config=run['pinned']['definition'].get('manage_splime')
        if not config:fail('management_scope_denied','This saved Agent version has no SPLIME management grant.')
        # Exporting an existing Agent is not a grant to the owner control plane.
        if run.get('mcp_connection_id') or run.get('caller',{}).get('kind')=='mcp':
            fail('management_scope_denied','SPLIME management is not exposed through an MCP export.')
        ancestor=run.get('parent_run_id')
        while ancestor:
            parent=self.agents._read(ancestor)
            self.child_scope(parent['pinned']['definition'].get('manage_splime'),config)
            ancestor=parent.get('parent_run_id')
        checked(self.agents,config)
        return config

    @staticmethod
    def child_scope(parent,child):
        if not child:return
        if not parent:fail('management_scope_denied','A delegate cannot gain SPLIME control absent from its parent grant.')
        for key in ('functions','agents','processes','sources','models'):
            if not {digest(v) for v in child[key]}<={digest(v) for v in parent[key]}:
                fail('management_scope_denied','The child Agent management scope exceeds its parent.')
        for key in ('allow_create','allow_run','allow_automation','allow_agent_drafts'):
            if child[key] and not parent[key]:fail('management_scope_denied','The child Agent action scope exceeds its parent.')
        if child['approval']=='auto' and parent['approval']!='auto':fail('management_scope_denied','A child Agent cannot bypass the parent Ask review policy.')

    def _context_key(self,run):
        conversation=run.get('chat_context',{}).get('conversation_id')
        return 'agent-management/chat/'+conversation if conversation else None

    def _context(self,run):
        result={'processes':[],'runs':[],'operations':[],'denied':[]}
        key=self._context_key(run)
        if key:
            saved=self.service.studio.read(key,getattr(self.agents._transactions,'db',None))
            # Conversations may choose another Agent. A grant never transfers.
            if saved and saved.get('agent_id')==run['pinned']['id']:result.update(saved)
        for key in ('processes','runs','operations','denied'):
            result[key]=list(dict.fromkeys(result[key]+run.get('management_'+key,[])))
        return result

    def remember(self,entity,key,value):
        with self.agents.lock:
            run=self.agents._read(entity);values=run.setdefault('management_'+key,[])
            if value not in values:values.append(value)
            self.agents._save(run)
            context_key=self._context_key(run)
            if context_key:
                context=self._context(run);context['agent_id']=run['pinned']['id']
                self.service.studio.write(context_key,context,getattr(self.agents._transactions,'db',None))

    def process(self,run,entity,version=None):
        config=self.right(run)
        allowed={(p['id'],p['version']) for p in config['processes']}
        selected=any(process_id==entity for process_id,_ in allowed)
        if not selected and entity not in self._context(run)['processes']:
            fail('management_scope_denied','Select this process in the saved Agent grant or create its draft through this Agent.')
        if version is not None and selected and (entity,version) not in allowed and entity not in self._context(run)['processes']:
            fail('management_scope_denied','This process version is outside the selected grant.')
        return self.processes.get(entity,version)

    def selected_version(self,run,entity,requested=None):
        if requested is not None:return requested
        if entity not in self._context(run)['processes']:
            return next((p['version'] for p in self.right(run)['processes'] if p['id']==entity),None)
        return self.processes.get(entity)['saved_version']

    def _run(self,run,entity,*,read_only=False):
        if entity not in self._context(run)['runs']:
            selected=run.get('chat_context',{}).get('workspace') or {}
            if not read_only or selected.get('run_id')!=entity:
                fail('management_scope_denied','Only accepted conversation runs or an explicitly selected, scoped workspace result may be read. Selection does not grant cancellation or retry.')
            value=self.processes.run(entity)
            if value['snapshot']['process_id']!=selected.get('process_id') or value['snapshot']['process_version']!=selected.get('version'):
                fail('management_scope_denied','The selected workspace process/version does not match this result.')
            self.process(run,selected['process_id'],selected['version'])
            return value
        value=self.processes.run(entity);self.process(run,value['snapshot']['process_id'])
        return value

    def operation(self,run,call):
        key=str(run['tool_index'])+'/'+digest(call)
        with self.agents.lock:
            saved=self.agents._read(run['id']);operations=saved.setdefault('management_call_operations',{})
            if key not in operations:
                operations[key]=new_id();self.agents._save(saved)
            return operations[key]

    def project(self,value,run,kind=None,id=None):
        raw=json.dumps(value,ensure_ascii=False,allow_nan=False)
        truncated=len(raw.encode())>8192
        reference={'kind':kind or 'ProcessMetadata','id':id or run['id']}
        if truncated:
            # Budget the encoded projection, including JSON escaping. Preview's
            # working budget alone is not a serialized-byte bound.
            for budget in (4096,2048,1024,512,128,16):
                source=self._results_projection(value,id,budget) if kind=='ProcessRun' else value
                projected=source if source is not value else _bounded_preview(source,budget)[0]
                if isinstance(projected,dict):
                    projected['preview_only']=True
                    projected['preview_notice']='Bounded preview; omitted rows/values are not complete results. Originals remain at the exact result reference. Repeating the same results call does not page omitted data.'
                    if isinstance(value,dict) and isinstance(value.get('items'),list) and isinstance(projected.get('items'),list):
                        projected['items_total']=len(value['items'])
                        if len(projected['items'])<len(value['items']):
                            projected['has_more']=True;projected['next_offset']=value.get('offset',0)+len(projected['items'])
                content=json.dumps(projected,ensure_ascii=False,allow_nan=False)
                if len(content.encode())<=8192:break
            else:
                content=json.dumps({'preview_only':True,'preview_notice':'The value exceeds the tool preview limit. Open the exact original result reference.','full_result_ref':reference},ensure_ascii=False)
        else:content=raw
        from .agents import instruction_flags
        return {'is_error':False,'truncated':truncated,'content':content,
            'full_result_ref':reference,**({'limit_reason':'bounded_structured_preview'} if truncated else {}),
            'instruction_flags':instruction_flags(raw,[t['function']['name'] for t in run['pinned']['schemas']])}

    @staticmethod
    def _results_projection(value,run_id,budget):
        from itertools import islice
        from .result_presentation import refs
        if not isinstance(value,dict):return value
        nested=isinstance(value.get('results'),dict)
        results=value['results'] if nested else value
        if not isinstance(results.get('outputs'),dict):return value
        outputs=results['outputs'];selected=list(outputs.items())[:8]
        per_output=max(64,min(1536,budget//max(1,len(selected))))
        projected={key:deepcopy(item) for key,item in results.items() if key!='outputs'}
        projected['outputs']={};projected['outputs_total']=len(outputs);projected['outputs_omitted']=max(0,len(outputs)-len(selected))
        for name,item in selected:
            entry={key:deepcopy(item[key]) for key in ('run_id','process_id','version','stale','current_draft_revision') if key in item}
            entry['value'],entry['value_truncated']=_bounded_preview(item.get('value'),per_output)
            entry['schema'],entry['schema_truncated']=_bounded_preview(item.get('schema',{}),min(384,per_output))
            entry['artifact_refs']=list(islice(refs(item.get('value')),8))
            entry['full_result_ref']={'kind':'ProcessOutput','id':run_id or results.get('run_id'),'output':name}
            entry['original_url']='/personal/v1/process-runs/'+quote(str(run_id or results.get('run_id')),safe='')+'/outputs/'+quote(name,safe='')
            projected['outputs'][name]=entry
        return {**{key:item for key,item in value.items() if key!='results'},'results':projected} if nested else projected

    def proposal(self,entity,call,review,execute_callback,*,force_review=False):
        run=self.agents._check(entity);config=self.right(run);pending=run.get('pending')
        fingerprint=digest({'name':call['name'],'arguments':call['arguments']})
        root=self.agents._read(run['root_run_id'])
        if fingerprint in self._context(run)['denied'] or fingerprint in root.get('management_denied',[]):
            fail('owner_already_denied','The owner denied this exact management action. It was not retried.')
        if not pending or pending.get('kind')!='process_change':
            self.agents._reserve(entity,tool_calls=1)
            pending={'kind':'process_change','id':new_id(),'name':call['name'],
                'arguments':deepcopy(call['arguments']),'review':deepcopy(review),
                'caller':run['caller'],'root_run_id':run['root_run_id'],'call_index':run['tool_index'],
                'call_digest':digest(call),'fingerprint':fingerprint,'operation_id':self.operation(run,call),'force_review':force_review}
            pending['digest']=digest(pending)
            self.agents._event(entity,'process_proposed',proposal=pending,**{k:review[k] for k in ('process_id','process_run_id') if k in review})
            automatic=config['approval']=='auto' and config['auto_confirmed'] and not force_review
            self.agents._update(entity,pending=pending,decision='management_auto' if automatic else None,
                state='running' if automatic else 'waiting_for_answer')
            if not automatic:
                self.agents._event(entity,'approval_requested',proposal=pending);return None
        run=self.agents._check(entity);self.right(run);now=run.get('pending')
        if not now or now['id']!=pending['id'] or now['digest']!=pending['digest'] or now['call_digest']!=digest(call) or now['call_index']!=run['tool_index'] or run.get('decision') not in {'approve','management_auto'}:
            fail('proposal_changed','Review the exact management proposal again.',409)
        if run.get('decision')=='management_auto' and (config['approval']!='auto' or not config['auto_confirmed'] or pending.get('force_review')):
            fail('management_scope_denied','Automatic management permission is no longer valid.')
        result=execute_callback()
        self.remember(entity,'operations',pending['operation_id'])
        with self.agents.lock:
            saved=self.agents._read(entity)
            saved.setdefault('management_call_results',{})[pending['operation_id']]=deepcopy(result)
            self.agents._save(saved)
        return result

    def _agent_scope(self,run,entity,seen=()):
        config=self.right(run);item=self.agents.get(entity)
        if entity not in config['agents'] or entity in seen:fail('management_scope_denied','This Agent step is outside the exact granted acyclic Agent versions.')
        if item['agent_id']==self.agents.get(run['pinned']['id'])['agent_id']:fail('agent_cycle','An active Agent cannot invoke or rewrite its own family through a process.')
        definition=item['definition']
        for tool in definition['tools']:
            if tool['engine']!='native' or self.agents._function(tool['function_ref'])['id'] not in config['functions']:
                fail('management_scope_denied','The child Agent Function scope exceeds the parent management grant.')
        if definition.get('propose_function'):fail('management_scope_denied','A process child Agent cannot introduce unreviewed code through the parent process grant.')
        child=definition.get('manage_splime')
        self.child_scope(config,child)
        if definition['model_profile'] not in {m['profile'] for m in config['models']}:fail('management_scope_denied','Select the child Agent exact model profile in the parent grant.')
        for child in definition['delegates']:self._agent_scope(run,self.agents._agent_ref(child['agent_ref'])['id'],seen+(entity,))

    def graph_right(self,run,graph):
        config=self.right(run)
        # Validate direct process inclusions before flattening, then every leaf.
        for step in graph.get('steps',[]):
            if step.get('kind')=='process':self.process(run,step.get('entity'),step.get('version'))
        plan=self.processes._plan(graph)
        for step in plan['graph']['steps']:
            kind=step['kind']
            if kind=='function':
                if step['entity'] not in config['functions']:fail('management_scope_denied','Select this exact Function version in the Agent grant.')
                item=self.service.local_python.functions.get(step['entity'])
                if item['state']!='approved':fail('approval_required','The selected Function approval was revoked.')
                access=item.get('model_access') or {}
                profiles=set(access.get('profiles',[]))
                for rule in access.get('tasks',{}).values():profiles.update(rule.get('profiles',[]))
                if 'auto' in profiles or not profiles<={m['profile'] for m in config['models']}:
                    fail('management_scope_denied','The Function model scope exceeds the exact parent model grant.')
            elif kind=='agent':self._agent_scope(run,step['entity'])
            elif not any(m['profile']==step.get('profile') and m['revision']==self.service.local_ai.profile(m['profile'])['revision'] for m in config['models']):
                fail('management_scope_denied','Select this exact model profile revision in the Agent grant.')
        self.inputs_right(run,graph)
        return plan

    def review_operations(self,run,graph):
        plan=self.graph_right(run,graph);values=[]
        for sid,operation in plan['operations'].items():
            value={'step':sid,**{key:deepcopy(operation[key]) for key in ('kind','entity','name','version','profile','task','inputs','outputs','requirements','side_effects','model_access') if key in operation}}
            if operation['kind']=='function':
                function=self.service.local_python.functions.get(operation['entity'])
                value['approved_definition']={key:deepcopy(function[key]) for key in ('source','source_digest','execution_digest','dependencies','dependency_lock','code_placement','sandbox_profile','sandbox_digest','trust_mode','model_access','environment','runtime','provided_dependencies') if key in function}
            elif operation['kind']=='agent':
                agent=self.agents.get(operation['entity'])
                value['approved_definition']={'definition_digest':agent['definition_digest'],'agent_ref':agent['agent_ref'],'definition':deepcopy(agent['definition'])}
            else:value['model_snapshot']=deepcopy(operation.get('definition_identity',{}))
            values.append(value)
        return values

    def inputs_right(self,run,value):
        config=self.right(run);allowed={digest(s) for s in config['sources']};media=set(run.get('media',[]))
        for ref in config['sources']:
            source=self.service.sources.get(ref['source_id'],ref['revision'])
            from .task_models import TaskModels
            media.update(TaskModels._refs(source))
        pending=[value]
        while pending:
            item=pending.pop()
            if isinstance(item,dict):
                if 'source_id' in item:
                    if set(item)!={'source_id','revision'} or digest(item) not in allowed:fail('management_scope_denied','Use only the selected immutable source revisions.')
                if 'media_ref' in item and item['media_ref'] not in media:fail('media_scope_denied','This file is outside the selected inputs.')
                pending.extend(item.values())
            elif isinstance(item,list):pending.extend(item)
            elif isinstance(item,str) and item.startswith('media:') and item not in media:fail('media_scope_denied','This file is outside the selected inputs.')

    def catalog(self,entity,call):
        run=self.agents._check(entity);config=self.right(run);args=call['arguments'];action=args['action']
        self.agents._reserve(entity,tool_calls=1)
        if action=='preview':
            refs=[ref for ref in config['sources'] if ref['source_id']==args.get('entity')
                  and (not args.get('version') or ref['revision']==args['version'])]
            if len(refs)!=1 or args.get('kind','source')!='source':
                fail('management_scope_denied','Choose one exact Source revision from this Agent grant.')
            ref=refs[0]
            preview=self.service.sources.preview(ref['source_id'],ref['revision'],args.get('options'))
            from .artifact_preview import compact_preview
            result=compact_preview(preview,maximum_bytes=6144)
            view=self.project({**result,'source_ref':ref,
                'options':preview.get('options',{}),
                'read_scope':'bounded_preview','complete_dataset':False,
                'file_access':'Use the exact source_ref as a process file input. In an owner-reviewed Function read its resolved artifact with client.artifacts.open/rows/inspect. A source_ref or media: reference is not a filesystem path.'},run,
                kind='SourcePreview',id=ref['source_id'])
            view['truncated']|=bool(preview.get('truncated') or any(result['projection'].get(key) for key in ('sample_rows_omitted','columns_omitted','sheets_omitted')))
            view['full_result_ref']['revision']=ref['revision']
            return view
        def descriptor(kind,item):
            value=self.processes.describe(kind,**item)
            value.pop('definition_identity',None)
            return value
        items=[]
        for kind,key in (('function','functions'),('agent','agents')):
            for item in config[key]:items.append(descriptor(kind,{'entity':item}))
        for item in config['processes']:items.append(descriptor('process',{'entity':item['id'],'version':item['version']}))
        for item in self._context(run)['processes']:
            process=self.processes.get(item)
            if process['saved_version']:items.append(descriptor('process',{'entity':item,'version':process['saved_version']}))
        for item in config['models']:
            for task in self.service.local_ai.profile(item['profile']).get('tasks',[]):
                if task=='text.embed':continue
                items.append(descriptor('text' if task=='chat' else 'native',{'profile':item['profile'],'task':task}))
        for ref in config['sources']:
            value=self.service.sources.get(ref['source_id'],ref['revision'])
            items.append({'kind':'source','source_kind':value['kind'],'entity':ref['source_id'],'version':ref['revision'],
                'source_ref':ref,'read_scope':'metadata_only',
                'file_access':'Use preview for a bounded schema/sample. Pass source_ref as a process file input; approved Functions receive a resolved artifact for client.artifacts.open/rows/inspect, never a filesystem path.',
                **{k:v for k,v in value.items() if k not in {'value','items','media_ref','id','kind'}}})
        if action in {'describe','source'}:
            selected=next((x for x in items if (action!='source' or x['kind']=='source') and (not args.get('kind') or x['kind']==args['kind']) and (x.get('entity')==args.get('entity') if args.get('entity') else x.get('profile')==args.get('profile')) and (not args.get('task') or x.get('task')==args['task']) and (not args.get('version') or x['version']==args['version'])),None)
            if selected is None:fail('management_scope_denied','The selected metadata is outside the saved grant or unavailable.')
            value=selected
        else:
            needle=args.get('query','').casefold();kind=args.get('kind')
            items=[x for x in items if (not kind or x['kind']==kind) and needle in json.dumps(x,ensure_ascii=False).casefold()]
            offset=args.get('offset',0);limit=args.get('limit',12)
            value={'items':items[offset:offset+limit],'offset':offset,'has_more':len(items)>offset+limit,'management_version':1,
                'conversation_processes':self._context(run)['processes'],'conversation_runs':self._context(run)['runs']}
        return self.project(value,run)

    def execute(self,entity,call):
        return self._traced(entity,call,lambda:self._execute(entity,call))

    def _traced(self,entity,call,callback):
        run=self.agents._check(entity)
        if not any(t.get('type')=='tool_start' and t.get('management_call_id')==call['id'] for t in run['trace']):
            self.agents._event(entity,'tool_start',name=call['name'],engine='management',management_call_id=call['id'],arguments=call['arguments'])
        result=callback()
        if result is not None:
            self.agents._event(entity,'tool_result',name=call['name'],engine='management',management_call_id=call['id'],tool_view=result)
        return result

    def _execute(self,entity,call):
        try:
            if call['name']=='splime_catalog':return self.catalog(entity,call)
            return self._process_call(entity,call)
        except (PythonFailure,PersonalError,ModelError,LocalFailure) as exc:
            message=getattr(exc,'public_message',None) or 'The process request does not match the supported schema or current saved state.'
            self.agents._event(entity,'management_error',name=call['name'],code=exc.code,message=message)
            return {'is_error':True,'code':exc.code,'content':message,
                'field':getattr(exc,'details',{}).get('field',getattr(exc,'field',None)),'repair':'Read the current scoped metadata/revision; correct the field or ask the owner to review a new grant. No replacement was selected.'}
        except (KeyError,TypeError) as exc:
            self.agents._event(entity,'management_error',name=call['name'],code='invalid_schema',message='A required process field is missing or has the wrong type.')
            return {'is_error':True,'code':'invalid_schema','field':str(exc),'content':'Supply the exact process/run identity and fields required by this action. No replacement was selected.'}

    def automation_execute(self,entity,call):
        return self._traced(entity,call,lambda:self._automation_execute(entity,call))

    def _automation_execute(self,entity,call):
        from .agent_automation import AgentAutomation
        try:return AgentAutomation(self).execute(entity,call)
        except (PythonFailure,PersonalError,ModelError,LocalFailure) as exc:
            message=getattr(exc,'public_message',None) or 'The exact automation target, schema or approved dependency is unavailable.'
            self.agents._event(entity,'management_error',name=call['name'],code=exc.code,message=message)
            return {'is_error':True,'code':exc.code,'content':message,
                'repair':'Read the exact current target and ask the owner to review its requirements. No policy or approval was changed.'}

    def _process_call(self,entity,call):
        run=self.agents._check(entity);config=self.right(run);args=call['arguments'];action=args['action'];op=self.operation(run,call)
        previous=self.agents._read(entity).get('management_call_results',{}).get(op)
        if previous is not None:return deepcopy(previous)
        target=args.get('process_id');item=None
        if target:item=self.process(run,target,self.selected_version(run,target,args.get('version')) if action in {'clone','run'} else args.get('version') if action=='get' else None)
        if action=='receipt':
            operation=args.get('operation_id')
            if operation not in self._context(run)['operations']+list(run.get('management_call_operations',{}).values()):fail('management_scope_denied','Only this conversation’s operation receipts may be read.')
            return self.project(self.processes.receipt(operation),run)
        if action in {'status','results','cancel','retry'}:
            current=self._run(run,args.get('run_id'),read_only=action in {'status','results'});target=current['snapshot']['process_id'];item=self.process(run,target)
            if action in {'status','results'}:
                self.agents._reserve(entity,tool_calls=1)
                value=self._run_projection(current) if action=='status' else self.processes.results(current['id'])
                return self.project(value,run,'ProcessRun',current['id'])
        if action=='get':self.agents._reserve(entity,tool_calls=1);return self.project(item,run,'Process',target)
        if action=='validate':
            self.agents._reserve(entity,tool_calls=1);graph=args.get('graph',item['graph']);self.graph_right(run,graph)
            value=self.processes.validate(target,{'graph':graph});value.pop('requirements',None)
            return self.project(value,run,'Process',target)
        if action=='diff':
            self.agents._reserve(entity,tool_calls=1)
            return self.project(self.processes.diff(target,args.get('from_version'),args.get('to_version')),run,'Process',target)
        if action in {'create','clone'} and not config['allow_create']:fail('management_scope_denied','Creating or cloning process drafts is disabled in this saved grant.')
        if action in {'run','retry'} and not config['allow_run']:fail('management_scope_denied','Process execution is disabled in this saved grant.')
        if action not in {'create','clone','change','save','run','cancel','retry'}:fail('invalid_schema','Choose a supported process action.',422)
        if action not in {'create'} and not item:fail('invalid_schema','Provide the exact process_id.',422)
        if action=='create' and args.get('graph'):self.graph_right(run,args['graph'])
        if action in {'save','run'}:self.graph_right(run,item['graph'])
        if action=='change':
            current=self.processes.get(target)
            if current['draft_revision']!=args.get('expected_revision'):fail('process_conflict','The draft changed. Read the current revision before proposing changes.',409)
            preview=self.change_preview(current['graph'],args.get('changes'))
            self.graph_right(run,preview)
        if action=='run':
            self.inputs_right(run,args.get('inputs',{}))
            if args.get('reuse_run'):self._run(run,args['reuse_run'])
        review={'summary':action.title()+' '+(item['name'] if item else args.get('name','process draft')),
            'requirements':{'functions':config['functions'],'agents':config['agents'],'models':config['models'],
                'sources':config['sources'],'budgets':item['graph']['budgets'] if item else (args.get('graph') or {}).get('budgets')},
            'scope':'Exact saved Agent management grant; no new code approval, model replacement or file-folder permission.',
            **({'process_id':target} if target else {}),**({'process_run_id':args['run_id']} if args.get('run_id') else {})}
        review_graph=preview if action=='change' else args.get('graph') if action=='create' else item['graph'] if item else None
        if review_graph:
            review['operations']=self.review_operations(run,review_graph)
            review['plan']={'graph':deepcopy(review_graph),'inputs':deepcopy(args.get('inputs',{})),
                'selected_version':item.get('selected_version',item['saved_version']) if item else None,
                'agent_budget_ceiling':deepcopy(run['budgets']),'execution_mode':'sequential dependency order'}
        def execute():
            fresh=self.agents._check(entity);self.right(fresh)
            if target:self.process(fresh,target)
            if action=='create':
                value=self.processes.create({'operation_id':op,'name':args.get('name','Agent process'),**({'graph':args['graph']} if args.get('graph') else {})})
                self.remember(entity,'processes',value['id']);return self.project(value,fresh,'Process',value['id'])
            if action=='clone':
                value=self.processes.clone(target,{'operation_id':op,'version':self.selected_version(fresh,target,args.get('version')),'name':args.get('name',item['name']+' copy')})
                self.remember(entity,'processes',value['id']);return self.project(value,fresh,'Process',value['id'])
            if action=='change':
                # A temporary in-memory command preview shares the same pure
                # command builder; the CAS commit is still the ordinary service.
                changes=args.get('changes')
                self.graph_right(fresh,self.change_preview(self.processes.get(target)['graph'],changes))
                value=self.processes.command(target,{'operation_id':op,'expected_revision':args.get('expected_revision'),'changes':changes})
                return self.project(value,fresh,'Process',target)
            if action=='save':
                self.graph_right(fresh,self.processes.get(target)['graph'])
                value=self.processes.save(target,{'operation_id':op,'expected_revision':args.get('expected_revision')})
                self.remember(entity,'processes',target);return self.project(value,fresh,'Process',target)
            if action in {'run','retry'}:return self._execute_run(entity,call,op,target,current if action=='retry' else None)
            value=self.processes.cancel(args['run_id']);return self.project(self._run_projection(value),fresh,'ProcessRun',value['id'])
        return self.proposal(entity,call,review,execute,force_review=action=='retry' and args.get('confirm_effect_retry') is True)

    @staticmethod
    def change_preview(graph,changes):
        """No writes: scope/schema preflight before the ordinary atomic command."""
        graph=deepcopy(graph)
        if not isinstance(changes,list):fail('process_invalid','Provide an atomic list of structural changes.',422)
        for change in changes:
            if not isinstance(change,dict):fail('process_invalid','Provide a structured process change.',422)
            op=change.get('op');sid=change.get('id')
            if op=='add_step':graph['steps'].append(deepcopy(change['step']))
            elif op=='replace_step':graph['steps']=[deepcopy(change['step']) if s['id']==sid else s for s in graph['steps']]
            elif op=='remove_step':graph['steps']=[s for s in graph['steps'] if s['id']!=sid]
            elif op in {'link','unlink'}:
                step=next((s for s in graph['steps'] if s['id']==sid),None)
                if step is None:fail('process_port_missing','The selected instance is unavailable.',422)
                if op=='link':step.setdefault('bindings',{})[change['input']]=deepcopy(change['binding'])
                else:step.setdefault('bindings',{}).pop(change['input'],None)
            elif op in {'set_fields','set_outputs','set_budgets'}:graph[op.removeprefix('set_')]=deepcopy(change[op.removeprefix('set_')])
            elif op!='rename':fail('process_invalid','Unsupported process change.',422)
        return graph

    @staticmethod
    def _run_projection(value):
        result={k:deepcopy(value[k]) for k in ('id','name','state','end_confirmed','usage','error','cancel_requested','recovery_required') if k in value}
        # Actual inputs/results stay in the existing run/Task, not repeated in
        # every LLM status message. Public outputs have their own bounded view.
        result['steps']=[{k:deepcopy(step[k]) for k in ('id','state','child_id','end_confirmed','error','reused_from') if k in step} for step in value.get('steps',[])]
        return result

    def _execute_run(self,entity,call,op,target,prior=None):
        from .agents import StopAgent
        args=call['arguments'];run=self.agents._check(entity);config=self.right(run)
        if not config['allow_run']:fail('management_scope_denied','Process execution is disabled.')
        version=self.selected_version(run,target,args.get('version'))
        item=self.process(run,target,version);self.graph_right(run,item['graph']);self.inputs_right(run,args.get('inputs',{}))
        if args.get('reuse_run'):self._run(run,args['reuse_run'])
        if prior and prior['snapshot'].get('agent_context',{}).get('agent_run_id')!=entity:
            fail('management_retry_unavailable','A previous Agent turn owns this run’s budget. Review and retry it explicitly in Studio; no old grant was extended.',409)
        remaining={k:run['budgets'][k]-run['usage'][k]-run['allocation'][k] for k in ('tokens','tool_calls','steps')}
        # proposal() already charged the launch. Keep a model turn and
        # minimal input/output capacity for reporting the result.
        seconds = int(self.agents._remaining(run))
        if seconds < 1 or remaining['steps'] <= 1 or remaining['tokens'] <= 2:
            fail('process_budget','Leave time, one model turn and tokens for a reply. Review the plan or limits.',429)
        calls = min(remaining['tool_calls'], remaining['steps']-1)
        if calls < 1:
            fail('process_call_budget','No shared calls remain. Review the stages or increase the limit.',429)
        requested = item['graph']['budgets']
        carved = {'tokens':min(requested['tokens'],remaining['tokens']-2),
                  'calls':min(requested['calls'],calls),'seconds':min(requested['seconds'],seconds)}
        # The controller holds budget capacity, never a compute/memory slot.
        with self.agents.lock:
            run=self.agents._check(entity)
            run['allocation']['tokens']+=carved['tokens'];run['allocation']['tool_calls']+=carved['calls'];run['allocation']['steps']+=carved['calls']
            run['active']={'kind':'process','id':None,'operation_id':op,'carved':carved};self.agents._save(run)
        context={'agent_run_id':entity,'root_run_id':run['root_run_id'],'budgets':carved,
            'depth_remaining':max(0,run['budgets']['depth']-run['depth']),'fanout_remaining':max(0,run['budgets']['fanout']-len(run['children']))}
        try:
            if prior:
                value=self.processes.retry(prior['id'],{'operation_id':op,'confirm_effect_retry':args.get('confirm_effect_retry',False),'budgets':{k:v+prior['usage'].get(k,0) for k,v in carved.items()}})
            else:
                value=self.processes.start(target,{'operation_id':op,'version':version,'inputs':args.get('inputs',{}),
                    **({'reuse_run':args['reuse_run']} if args.get('reuse_run') else {})},agent_context=context)
        except PythonFailure:
            # Service validation failures precede acceptance. Ambiguous OS or
            # transport failure deliberately keeps the carved budget held.
            with self.agents.lock:
                saved=self.agents._read(entity)
                for key,amount in (('tokens',carved['tokens']),('tool_calls',carved['calls']),('steps',carved['calls'])):saved['allocation'][key]-=amount
                saved['active']=None;self.agents._save(saved)
            raise
        self.remember(entity,'runs',value['id']);self.remember(entity,'operations',op)
        self.agents._update(entity,active={'kind':'process','id':value['id'],'operation_id':op,'carved':carved,'previous':prior['usage'] if prior else {}},state='running')
        self.agents._event(entity,'process_start',process_id=target,process_run_id=value['id'],operation_id=op,budgets=carved)
        while not value.get('end_confirmed'):
            self.agents._check(entity)
            if value.get('state') in {'outcome_unknown','unknown','interrupted'} or value.get('recovery_required'):
                raise StopAgent('unknown','Process execution needs reconciliation. Saved results and budget holds remain; no work was replayed.')
            time.sleep(.04);value=self.processes.run(value['id'])
            child=self.waiting_child(value)
            queued,queue_reason=self.queued_child(value)
            state='waiting_for_answer' if child else 'queued' if queued else 'running'
            with self.agents.lock:
                # Cancellation may arrive during the status read/sleep. Never
                # overwrite its accepted stop with a fresh queue projection.
                parent=self.agents._check(entity)
                pending={'child_run_id':child} if child else parent.get('pending')
                if not child and pending and pending.get('child_run_id'):pending=None
                if parent['state']!=state or parent.get('pending')!=pending or state=='queued' and parent.get('queue_reason')!=queue_reason:
                    self.agents._update(entity,state=state,pending=pending,queue_reason=queue_reason)
        self.settle(entity,value)
        result=self.processes.results(value['id'])
        view=self.project({'run':self._run_projection(value),'results':result},self.agents._read(entity),'ProcessRun',value['id'])
        view['is_error']=value['state']!='succeeded'
        self.agents._event(entity,'process_result',process_id=target,process_run_id=value['id'],state=value['state'],tool_view=view)
        return view

    def queued_child(self,value):
        """Project the accepted child wait, not Studio's aggregate DAG state.

        Studio may report a running process while its sole live child waits for
        admission. Only an accepted unfinished edge can own this queue clock.
        The process keeps its original wall-time budget and active boundary.
        """
        steps={s.get('id'):s for s in value['snapshot']['config'].get('steps',[])}
        for saved in value['steps']:
            if not saved.get('child_id') or saved.get('end_confirmed'):continue
            state=saved['state'];reason=saved.get('queue_reason')
            if steps.get(saved['id'],{}).get('kind')=='agent':
                child=self.agents._read(saved['child_id'])
                if child.get('parent_run_id')==value['snapshot'].get('agent_context',{}).get('agent_run_id'):
                    state=child['state'];reason=child.get('queue_reason')
            return state=='queued',reason
        return value['state']=='queued',value.get('queue_reason')

    def waiting_child(self,value):
        steps={s.get('id'):s for s in value['snapshot']['config'].get('steps',[])}
        for saved in value['steps']:
            if steps.get(saved['id'],{}).get('kind')=='agent' and saved.get('child_id') and not saved.get('end_confirmed'):
                child=self.agents._read(saved['child_id'])
                if child['state']=='waiting_for_answer' and child.get('parent_run_id')==value['snapshot'].get('agent_context',{}).get('agent_run_id'):
                    return child['id']
        return None

    def settle(self,entity,value):
        if not value.get('end_confirmed'):return False
        with self.agents.lock:
            run=self.agents._read(entity);active=run.get('active')
            if not active or active.get('kind')!='process' or active.get('id')!=value['id']:return True
            carved=active['carved'];calls=min(carved['calls'],value['usage']['calls']-active.get('previous',{}).get('calls',0))
            for key,amount in (('tokens',carved['tokens']),('tool_calls',carved['calls']),('steps',carved['calls'])):run['allocation'][key]-=amount
            run['usage']['tokens']+=value['usage']['tokens']-active.get('previous',{}).get('tokens',0);run['usage']['tool_calls']+=calls;run['usage']['steps']+=calls
            run['active']=None;self.agents._save(run)
        return True


def guard_process_dispatch(service,process_run):
    """Existing Studio invokes this before every child, including after revoke."""
    context=process_run['snapshot'].get('agent_context')
    if not context:return
    from .agents import StopAgent
    try:
        manager=AgentProcesses(service.agents);run=service.agents._check(context['agent_run_id'])
        manager.graph_right(run,process_run['snapshot']['graph'])
    except StopAgent as exc:fail('parent_agent_stopped',exc.message)

