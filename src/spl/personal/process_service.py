"""Owner process commands over Studio storage and its existing execution owner.

No worker, executor, model registry, polling thread or implicit code approval lives
here. Commands use the same SQLite transaction for CAS, immutable revision and
receipt. Existing Studio owns accepted work and its Tasks/END/resource lifecycle.
"""
from copy import deepcopy
import time
from threading import RLock

from .validation import new_id, validate, digest
from .local_python.service import PythonFailure
from .studio_presets import fail, input_values, field_schema, native_config
from .process_graph import (FORMAT, MAX_PARALLELISM, branch_limit, empty_graph, checked_graph, expand_graph,
                            to_pipeline, from_pipeline, affected, named, binding)


class ProcessService:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.studio = service.studio
        self.lock = RLock()

    def _read(self, key, c=None): return self.studio.read('process/'+key, c)
    def _write(self, key, value, c=None): return self.studio.write('process/'+key, value, c)

    def _mutation(self): self.service.local_python._mutation()

    def _receipt(self, operation, request, c):
        validate('personal_id', operation)
        prior = self._read('operation/'+operation, c)
        if prior and prior['digest'] != digest(request):
            fail('This command key belongs to different changes. Check the saved receipt before retrying.', code='idempotency_conflict', status=409)
        return prior

    def receipt(self, operation):
        validate('personal_id', operation)
        value = self._read('operation/'+operation)
        if not value: fail('No accepted process command has this key.', code='process_receipt_missing', status=404)
        return value

    def _record(self, operation, request, result, c):
        self._write('operation/'+operation, {'operation_id':operation, 'digest':digest(request), 'result':deepcopy(result), 'accepted_at':time.time()}, c)

    def get(self, entity, version=None, *, c=None):
        validate('personal_id', entity)
        if c is None:
            with self.store.transaction() as db: return self.get(entity, version, c=db)
        value = self._read('definition/'+entity, c)
        if not value: fail('This process is unavailable. Existing run history is preserved.', code='process_missing', status=404)
        if version is not None:
            if type(version) is not int or version < 1: fail('Select an exact saved process version.', code='process_version_missing', status=404)
            saved = self._read('revision/'+entity+'/'+str(version), c)
            if not saved: fail('This exact process revision is unavailable.', code='process_version_missing', status=404)
            return {**value, **saved, 'selected_version':version}
        return value

    def list(self, query='', offset=0, limit=24):
        offset = max(0, int(offset)); limit = max(1, min(100, int(limit)))
        with self.store.transaction() as c:
            rows = c.execute("SELECT body FROM experience WHERE id LIKE 'process/definition/%' AND instr(lower(json_extract(body,'$.name')),lower(?))>0 ORDER BY rowid DESC LIMIT ? OFFSET ?", (str(query), limit+1, offset)).fetchall()
        from .database import decode
        values=[decode(r[0]) for r in rows[:limit]]
        return {'items':[{k:v for k,v in item.items() if k!='graph'} for item in values], 'offset':offset, 'has_more':len(rows)>limit, 'format':FORMAT}

    def create(self, body, *, _request=None):
        self._mutation()
        if not isinstance(body, dict): fail('Provide a process name.', code='process_invalid')
        request = _request or {'action':'create', 'body':body}; operation = body.get('operation_id')
        name = body.get('name', 'Untitled process')
        if not isinstance(name, str) or not name.strip(): fail('Enter a process name.', 'name', code='process_invalid')
        graph = deepcopy(body.get('graph', empty_graph()))
        # An incomplete draft is allowed; save/run perform full validation.
        if not isinstance(graph, dict) or graph.get('schema_version') != 1: fail('Choose process schema version 1.', code='process_version_unsupported')
        graph={**empty_graph(),**graph}
        if any(not isinstance(graph[key],list if key in {'fields','steps'} else dict) for key in ('fields','steps','outputs','budgets')):
            fail('Provide input fields, steps, named outputs and budgets.',code='process_invalid')
        with self.lock, self.store.transaction() as c:
            prior = self._receipt(operation, request, c)
            if prior: return prior['result']
            entity = new_id(); now = time.time()
            value = {'id':entity, 'format':FORMAT, 'name':name.strip(), 'draft_revision':1, 'saved_version':0, 'saved_draft_revision':0, 'graph':graph, 'created_at':now, 'updated_at':now}
            self._write('definition/'+entity, value, c); self._record(operation, request, value, c)
            return value

    def command(self, entity, body):
        self._mutation(); request = {'action':'command', 'entity':entity, 'body':body}; operation = body.get('operation_id')
        with self.lock, self.store.transaction() as c:
            prior = self._receipt(operation, request, c)
            if prior: return prior['result']
            old = self.get(entity, c=c)
            if body.get('expected_revision') != old['draft_revision']:
                fail('This draft changed in another tab. Your proposed changes were not applied.', code='process_conflict', status=409)
            changes = body.get('changes')
            if not isinstance(changes, list): fail('Provide an atomic list of changes.', code='process_invalid')
            value = deepcopy(old); graph = value['graph']
            for change in changes:
                if not isinstance(change, dict): fail('Provide a process change.', code='process_invalid')
                op = change.get('op'); sid = change.get('id')
                if op in {'add_step', 'replace_step'}:
                    step = deepcopy(change.get('step'))
                    if not isinstance(step, dict): fail('Choose an operation and name its instance.', 'steps', code='process_invalid')
                    named(step.get('id'), 'steps'); matches = [i for i,s in enumerate(graph['steps']) if s['id'] == (sid if op == 'replace_step' else step['id'])]
                    if op == 'add_step':
                        if matches: fail('This instance name already exists.', 'steps', code='process_invalid')
                        graph['steps'].append(step)
                    else:
                        if not matches: fail('The step to replace is unavailable.', 'steps', code='process_port_missing')
                        if step['id'] != sid: fail('Replace retains the instance name. Clone to create another instance.', 'steps', code='process_invalid')
                        graph['steps'][matches[0]] = step
                elif op == 'remove_step':
                    if not any(s['id'] == sid for s in graph['steps']): fail('This step is unavailable.', code='process_port_missing')
                    graph['steps'] = [s for s in graph['steps'] if s['id'] != sid]
                elif op in {'link', 'unlink'}:
                    step = next((s for s in graph['steps'] if s['id'] == sid), None)
                    if step is None: fail('This step is unavailable.', code='process_port_missing')
                    target = named(change.get('input'), 'input')
                    if op == 'link': step.setdefault('bindings', {})[target] = binding(change.get('binding'))
                    else: step.setdefault('bindings', {}).pop(target, None)
                elif op in {'set_fields', 'set_outputs', 'set_budgets','set_task_context'}:
                    key = op.removeprefix('set_'); graph[key] = deepcopy(change.get(key))
                    if not isinstance(graph[key], list if key == 'fields' else dict): fail('Provide valid '+key+'.', key, code='process_invalid')
                elif op == 'rename':
                    if not isinstance(change.get('name'), str) or not change['name'].strip(): fail('Enter a process name.', 'name', code='process_invalid')
                    value['name'] = change['name'].strip()
                else: fail('Unsupported process change.', 'changes', code='process_invalid')
            from .process_inputs import preserve_contracts
            preserve_contracts(old['graph']['fields'],graph['fields'])
            value.update(draft_revision=old['draft_revision']+1, updated_at=time.time())
            self._write('definition/'+entity, value, c); self._record(operation, request, value, c)
            return value

    def _describe(self, step):
        kind = step['kind']; entity = step.get('entity'); version = step.get('version')
        if kind == 'process':
            item = self.get(entity, version)
            return {'kind':kind, 'entity':entity, 'version':item['selected_version'], 'name':item['name'], 'state':'saved', 'available':True,
                    'inputs':{'type':'object', 'properties':{f['id']:field_schema(f) for f in item['graph']['fields']}, 'required':[f['id'] for f in item['graph']['fields'] if f.get('required')], 'additionalProperties':False},
                    'file_ports':[f['id'] for f in item['graph']['fields'] if f['type']=='file'],
                    'outputs':{k:v['schema'] for k,v in item['graph']['outputs'].items()}, 'requirements':[]}
        if kind == 'mcp':
            result=self.service.external_mcp.operation(entity)
        elif kind == 'function':
            item = self.service.local_python.functions.get(entity)
            result = {'kind':kind, 'entity':entity, 'version':item['version'], 'name':item['name'], 'state':item['state'], 'available':item['state']=='approved',
                      'inputs':deepcopy(item['input_schema']), 'outputs':{'result':deepcopy(item.get('output_schema') or {}), 'json_text':{'type':'string'}},
                      'side_effects':item.get('side_effects', True), 'model_access':deepcopy(item.get('model_access')),
                      'requirements':[{k:deepcopy(item[k]) for k in ('source_digest','execution_digest','dependencies','dependency_lock','code_placement','sandbox_digest') if k in item}],
                      'definition_identity':{k:deepcopy(item[k]) for k in ('id','version','source_digest','execution_digest','dependency_lock','sandbox_digest','code_placement','model_access') if k in item}}
            from .task_ports import inspect_ports
            result['port_purposes']=inspect_ports(item)
        elif kind == 'agent':
            item = self.service.agents.get(entity)
            result = {'kind':kind, 'entity':entity, 'version':item['version'], 'name':item['name'], 'state':item['state'], 'available':item['state']=='approved',
                      'inputs':{'type':'object', 'properties':{'task':{'type':'string'}, 'media':{'type':'array','items':{'type':'string'}}}, 'required':['task'], 'additionalProperties':False},
                      'outputs':{'text':{'type':'string'}, 'json_text':{'type':'string'}},
                      'requirements':[{'approval':'exact approved Agent version'}], 'definition_identity':self.service.agents._pin(item)}
        elif kind in {'native', 'text'}:
            from .task_contracts import contract
            profile = step.get('profile')
            if not profile or profile == 'auto': fail('Choose an exact model profile. No automatic replacement is used.', 'profile', code='process_model_required')
            from .remote_profiles import external,resolve
            item = resolve(self.service,profile) if kind=='text' and external(profile) else self.service.local_ai.profile(profile)
            task = 'chat' if kind == 'text' else step.get('task')
            if task not in item.get('tasks', []): fail('This model does not support the selected operation.', 'profile', code='process_model_incompatible')
            if kind == 'native':
                if task in {'chat','text.embed'}: fail('This native task has no Studio executor. Use a Text operation for chat.', 'task', code='process_runtime_unavailable')
                schema = contract(task); inputs = schema['properties']['input']; outputs = self.studio.output_schemas(step, schema['$defs']['output'])
            else:
                inputs = {'type':'object', 'properties':{'task':{'type':'string'}, **{k:{'type':'string'} for k in step.get('bindings', {})}}, 'required':['task'], 'additionalProperties':False}
                outputs = {'text':{'type':'string'}, 'json_text':{'type':'string'}}
                if step.get('output_format') == 'json':
                    schema = step.get('output_schema')
                    if not schema: fail('Declare a JSON result schema; a model string is not automatically a structured object.', 'output_schema', code='process_schema_missing')
                    from .studio_presets import checked_field_schema
                    checked_field_schema(schema); outputs = {'result':schema, 'json_text':{'type':'string'}}
            result = {'kind':kind, 'profile':profile, **({'task':task} if kind=='native' else {}), 'version':item['revision'], 'name':item.get('title',profile), 'state':'configured', 'available':True,
                      'inputs':deepcopy(inputs), 'outputs':deepcopy(outputs), 'requirements':[{'model':profile, 'revision':item['revision']}],
                      'definition_identity':{k:deepcopy(item[k]) for k in ('id','revision','source','runtime','artifact','artifacts','runtime_spec','placement') if k in item}}
        else: fail('Choose a supported process operation.', code='process_invalid')
        if version is not None and version != result['version']: fail('This exact operation version changed or is unavailable.', 'version', code='process_operation_version', status=409)
        return result

    def describe(self, kind, entity=None, task=None, version=None, profile=None):
        return self._describe({'kind':kind, **({'entity':entity} if entity else {}), **({'task':task} if task else {}), **({'profile':profile} if profile else {}), **({'version':version} if version is not None else {})})

    def operation_index(self, query=''):
        """Stable kind/creation order. Resolve definitions only for the page.
        
        Old registry bindings lack a display name. Read those individually only
        for a name filter, without rewriting immutable versions on a read.
        """
        needle = query.casefold()
        for server,tool in self.service.external_mcp.catalog():
            if needle in (server['name']+' '+tool['name']+' mcp').casefold():
                yield {'kind':'mcp','entity':tool['id'],'version':1}
        for kind, table in (('function', 'function_versions'), ('agent', 'agent_versions')):
            with self.store.transaction() as c:
                rows = c.execute(f"""SELECT id, json_extract(body,'$.name') FROM {table}
                    WHERE json_extract(body,'$.state') != 'deleted' ORDER BY rowid DESC""").fetchall()
            for entity, name in rows:
                key = {'kind': kind, 'entity': entity}
                if needle and name is None:
                    name = self._describe(key)['name']
                if not needle or needle in name.casefold():
                    yield key
        with self.store.transaction() as c:
            rows = c.execute("""WITH accepted AS (
                    SELECT rtrim(id,'0123456789') AS prefix, max(json_extract(body,'$.saved_version')) AS version
                    FROM experience WHERE id LIKE 'process/revision/%'
                        AND coalesce(json_extract(body,'$.exploratory'),0)=0 GROUP BY prefix
                )
                SELECT json_extract(d.body,'$.id'), a.version, json_extract(r.body,'$.name')
                FROM accepted a JOIN experience r ON r.id=a.prefix || a.version
                JOIN experience d ON d.id='process/definition/' || substr(a.prefix,length('process/revision/')+1,
                    length(a.prefix)-length('process/revision/')-1)
                ORDER BY d.rowid DESC""").fetchall()
        for entity, version, name in rows:
            if needle in name.casefold():
                yield {'kind':'process', 'entity':entity, 'version':version}
        from .remote_profiles import catalog
        for profile in catalog(self.service):
            if needle in profile['title'].casefold() or needle in 'remote chat':
                yield {'kind':'text','profile':profile['id'],'task':'chat'}
        profiles = self.service.local_ai.all_profiles()
        if isinstance(profiles, dict):
            profiles = profiles.get('items', profiles.get('profiles', []))
        for profile in profiles:
            for task in profile.get('tasks', []):
                if task == 'text.embed':
                    continue
                if needle in profile.get('title',profile['id']).casefold() or needle in task.casefold():
                    yield {'kind':'text' if task=='chat' else 'native', 'profile':profile['id'], 'task':task}

    def operations(self, query='', offset=0, limit=24):
        from itertools import islice
        offset = max(0, int(offset))
        limit = max(1, min(100, int(limit)))
        keys = list(islice(self.operation_index(str(query)), offset, offset+limit+1))
        return {'items':[self._describe(key) for key in keys[:limit]], 'offset':offset,
                'has_more':len(keys)>limit, 'format':FORMAT, 'execution_mode':'sequential dependency order'}

    def _plan(self, graph, entity='root'):
        return expand_graph(checked_graph(graph, self._describe, self.get), self._describe, self.get, namespace=entity)

    def workspace_card(self, entity, version=None):
        card = self.get(entity, version)
        if version is None:
            return card
        limit = 1
        steps = card['graph']['steps']
        if len(steps) > 1 or any(step['kind'] == 'process' for step in steps):
            try:
                limit = branch_limit(self._plan(card['graph'], entity))
            except PythonFailure:
                # History stays readable after a grant is revoked. Launch
                # independently validates every live dependency.
                limit = 1
        return {**card, 'branch_limit': limit}

    def validate(self, entity, body=None):
        item = self.get(entity); graph = (body or {}).get('graph', item['graph']); plan = self._plan(graph, entity)
        # Actual SDK validator also runs; no source execution is involved.
        pipeline = to_pipeline(graph, self._describe, self.get, namespace=entity)
        return {'valid':True, 'graph':checked_graph(graph, self._describe, self.get)['graph'], 'expanded_graph':plan['graph'], 'order':plan['order'],
                'dependencies':plan['dependencies'], 'provenance':plan['provenance'], 'execution_mode':'sequential dependency order',
                'sdk_nodes':len(pipeline.nodes), 'requirements':[{'step':sid, 'operation':deepcopy(operation)} for sid,operation in plan['operations'].items()]}

    def save(self, entity, body, *, exploratory=False):
        self._mutation(); request = {'action':'save', 'entity':entity, 'body':body}; operation = body.get('operation_id')
        with self.lock:
            with self.store.transaction() as c:
                prior = self._receipt(operation, request, c)
                if prior: return prior['result']
                value = deepcopy(self.get(entity, c=c))
                if value['draft_revision'] != body.get('expected_revision'): fail('The process draft changed. Review the new revision before saving.', code='process_conflict', status=409)
            # Registry/schema inspection owns its own reader transaction. The
            # expected revision is rechecked in the atomic commit below.
            graph = checked_graph(value['graph'], self._describe, self.get)['graph']
            self._plan(graph, entity)
            value.update(graph=graph, saved_version=value['saved_version']+1, saved_draft_revision=value['draft_revision'], updated_at=time.time())
            revision = {'graph':deepcopy(graph), 'name':value['name'], 'saved_at':value['updated_at'], 'graph_digest':digest(graph), 'saved_version':value['saved_version']}
            if exploratory: revision['exploratory']=True
            with self.store.transaction() as c:
                current = self.get(entity,c=c)
                if current['draft_revision'] != body.get('expected_revision') or current['saved_version'] != value['saved_version']-1:
                    fail('The process changed while its dependencies were checked. Review the new revision.',code='process_conflict',status=409)
                self._write('revision/'+entity+'/'+str(value['saved_version']),revision,c); self._write('definition/'+entity,value,c); self._record(operation,request,value,c)
            return value

    def clone(self, entity, body):
        item = self.get(entity, body.get('version'))
        return self.create({'operation_id':body.get('operation_id'), 'name':body.get('name',item['name']+' copy'), 'graph':item['graph']},
                           _request={'action':'clone','entity':entity,'body':body})

    def diff(self, entity, from_version=None, to_version=None):
        old = self.get(entity, from_version); new = self.get(entity, to_version)
        before = self._plan(old['graph'],entity)['graph']; after = self._plan(new['graph'],entity)['graph']
        return {'process_id':entity, 'from_version':from_version, 'to_version':to_version, 'changed_steps':affected(before,after), 'graph_changed':digest(before)!=digest(after), 'before':old['graph'], 'after':new['graph']}

    def export_pipeline(self, entity, version=None):
        item = self.get(entity, version)
        return to_pipeline(item['graph'], self._describe, self.get, namespace=entity)

    def import_pipeline(self, pipeline, body):
        graph = from_pipeline(pipeline); self._plan(graph)
        return self.create({**body, 'graph':graph})

    def snapshot(self, entity, body, *, scheduled=False, timeout=None, agent_context=None):
        """Freeze an exact saved process without accepting or executing work."""
        version = body.get('version', self.get(entity)['saved_version'])
        return self._snapshot(entity,self.get(entity,version),body,scheduled=scheduled,timeout=timeout,agent_context=agent_context)

    def _snapshot(self, entity, item, body, *, scheduled=False, timeout=None, agent_context=None):
        request = {'action':'run', 'entity':entity, 'body':body}
        if agent_context is not None: request['agent_context']=deepcopy(agent_context)
        version=item.get('selected_version')
        plan=self._plan(item['graph'], entity)
        parallelism = body.get('parallelism', 1)
        if type(parallelism) is not int or not 1 <= parallelism <= MAX_PARALLELISM:
            fail('Choose between 1 and 4 concurrent branches.', code='process_parallelism')
        if parallelism > 1 and (scheduled or agent_context is not None or body.get('step_review')):
            fail('Parallel branches require a manual run without step review.', code='process_parallelism')
        if not plan['order']: fail('Add an operation before running this process.', code='process_empty')
        from .remote_profiles import external
        destinations=sorted({s['profile'] for s in plan['graph']['steps'] if external(s.get('profile'))})
        if any(s['kind']=='mcp' for s in plan['graph']['steps']) and (scheduled or agent_context is not None):
            fail('External tools require a manual run in Studio.',code='mcp_confirmation',status=403)
        if destinations:
            if scheduled or agent_context is not None or body.get('remote_profiles')!=destinations:
                fail('Review the external text steps and confirm their destinations for this run in Studio.',
                     code='remote_studio_consent',status=403)
        raw_inputs = deepcopy(body.get('inputs', {})); sources = getattr(self.service,'sources',None)
        resolved = sources.resolve_inputs(raw_inputs, scope=('owner',self.store.owner_id)) if sources else raw_inputs
        values = input_values(item['graph']['fields'], resolved)
        from .process_inputs import validate_files
        validate_files(self.service,[*item['graph']['fields'],*plan['file_checks']],values)
        steps = []; metadata = {}
        for sid in plan['order']:
            original = next(s for s in plan['graph']['steps'] if s['id']==sid)
            step = {k:deepcopy(v) for k,v in original.items() if k not in {'reuse','when','version','output_schema'}}
            if step['kind'] in {'agent','text'}: step.setdefault('prompt','{{task}}')
            steps.append(step)
            metadata[sid] = {'dependencies':plan['dependencies'][sid], 'reuse':original['reuse'],
                             'when':deepcopy(original.get('when')), 'output_schema':deepcopy(original.get('output_schema')),
                             'identity':deepcopy(plan['operations'][sid].get('definition_identity', {})), 'operation':deepcopy(plan['operations'][sid]),
                             'provenance':deepcopy(plan['provenance'][sid])}
        config = {'kind':'workflow','fields':deepcopy(item['graph']['fields']),'steps':steps,'budgets':deepcopy(item['graph']['budgets'])}
        if agent_context:
            config['budgets'] = {key:min(amount,agent_context['budgets'][key]) for key,amount in config['budgets'].items()}
        snapshot = self.studio.snapshot(entity, values, manual_process=True, scheduled=scheduled, timeout=timeout, draft={'editor':{'name':item['name'],'config':config}})
        if destinations:snapshot['remote_profiles']=destinations
        snapshot.update(process_graph_version=1, process_id=entity, process_version=version, graph=deepcopy(item['graph']), expanded_graph=deepcopy(plan['graph']),
                        source_inputs=raw_inputs, source_provenance=sources.snapshot_inputs(raw_inputs) if sources else [], process_steps=metadata, public_outputs=deepcopy(plan['graph']['outputs']),
                        parallelism=parallelism,
                        execution_mode='bounded parallel branches' if parallelism>1 else 'sequential dependency order', replay_policy='explicit only', view_manifest_version=1,
                        process_request_digest=digest(request))
        if any(step['kind']=='text' for step in steps):
            from .process_prompts import VERSION
            snapshot['text_instruction_version']=VERSION
        if plan['graph'].get('task_context'):
            snapshot['dialogue']=deepcopy(plan['graph']['task_context']['dialogue'])
            from .task_conditions import check
            check(item['graph'],snapshot['inputs'])
            snapshot['effective_parameters']=check(plan['graph'],snapshot['inputs'])
        if body.get('step_review') is True and not scheduled and agent_context is None:
            snapshot['step_review']=True
            snapshot['inherited_file_rules']=[{'id':f['id'],'file_contract':deepcopy(f['file_contract'])}
                                              for f in plan['file_checks']]
        prior_run=None
        reuse_run = body.get('reuse_run')
        if reuse_run:
            prior_run = self.run(reuse_run)
            if prior_run['snapshot'].get('process_id') != entity: fail('Reuse only an earlier run of this process.', code='process_reuse_scope', status=409)
            snapshot['reuse_run'] = reuse_run
        if agent_context is not None: snapshot['agent_context']=deepcopy(agent_context)
        from .process_runtime import preflight
        snapshot['estimate'] = preflight(snapshot,prior=prior_run,media=self.service.media,owner_scope=('owner',self.store.owner_id))
        return snapshot

    def accepted_run(self, entity, body, *, agent_context=None):
        """Resolve an exact launch without ever dispatching a missing one."""
        operation = body.get('operation_id')
        request = {'action':'run', 'entity':entity, 'body':body}
        if agent_context is not None: request['agent_context']=deepcopy(agent_context)
        with self.lock:
            with self.store.transaction() as c:
                prior = self._receipt(operation, request, c)
                inner = self.studio.read('studio-operation/'+operation,c)
            if not prior and not inner:return None
            accepted=self.run(prior['result']['id'] if prior else inner['id'])
            if ((inner and inner['id']!=accepted['id']) or
                    accepted['snapshot'].get('process_request_digest')!=digest(request)):
                fail('This launch key belongs to a different accepted request. Review its receipt.',code='idempotency_conflict',status=409)
            if not prior:
                with self.store.transaction() as c:self._record(operation,request,{'id':accepted['id']},c)
            return accepted

    def verify_closed_launch(self, entity, operation):
        validate('personal_id', operation)
        with self.lock, self.store.transaction() as c:
            marker=self._read('closed-launch/'+operation,c)
            if (not marker or marker['entity']!=entity or self._read('operation/'+operation,c)
                    or self.studio.read('studio-operation/'+operation,c)):
                fail('Could not verify the closed launch.',code='process_conflict',status=409)

    def close_unaccepted_launch(self, entity, body):
        """An explicit owner decision. Serialize with start and fence late delivery."""
        self._mutation()
        with self.lock:
            run=self.accepted_run(entity, body)
            if run:return run
            with self.store.transaction() as c:
                self._write('closed-launch/'+body['operation_id'], {'entity':entity}, c)
        return None

    def start(self, entity, body, *, agent_context=None):
        self._mutation(); operation = body.get('operation_id'); request = {'action':'run', 'entity':entity, 'body':body}
        if agent_context is not None: request['agent_context']=deepcopy(agent_context)
        with self.lock:
            prior=self.accepted_run(entity,body,agent_context=agent_context)
            if prior:return prior
            if self._read('closed-launch/'+operation):
                fail('This pending launch was closed. Review a new run separately.',code='process_launch_closed',status=409)
            try:
                snapshot = self.snapshot(entity, body, agent_context=agent_context)
            except PythonFailure as exc:
                exc.before_acceptance=True
                raise
            accepted = self.studio.start({'operation_id':operation,'preset_id':entity,'inputs':{}}, snapshot=snapshot, source='Process '+entity)
            # Studio's own operation receipt is committed with run acceptance.
            # If this second receipt is lost, the stable Studio operation key
            # still returns the same run, never a second dispatch.
            with self.store.transaction() as c: self._record(operation,request,{'id':accepted['id']},c)
            return accepted

    def run(self, run_id):
        run = self.studio.run(run_id)
        if run['snapshot'].get('process_graph_version') != 1: fail('This is a legacy Studio run.', code='process_run_missing', status=404)
        if run.get('recovery_required') and not run.get('end_confirmed'):
            from .process_runtime import tick_run
            with self.studio.lock:
                tick_run(self.studio,run,observe_only=True)
                run = self.studio.read('studio-run/'+run_id)
        return run

    def continue_review(self,run_id,review_count):
        self._mutation()
        with self.studio.lock:
            run=self.run(run_id)
            if run['state']!='paused' or run.get('review_count')!=review_count or run['cancel_requested']:
                fail('Review the current step before continuing.',code='process_conflict',status=409)
            self.studio.verify_snapshot(run['snapshot'])
            run['attempt_started_at']=run.get('attempt_started_at',run['created_at'])+time.time()-run.pop('paused_at')
            run['state']='queued'
            self.studio.write('studio-run/'+run_id,run)
            self.studio.active.add(run_id)
            self.service.scheduler.wake()
            return run

    def results(self, run_id):
        run = self.run(run_id)
        from .process_runtime import value_for
        current=self.get(run['snapshot']['process_id'])
        changed=affected(run['snapshot']['graph'],current['graph'])
        stale_steps=[step['id'] for step in run['steps'] if any(step['id']==sid or step['id'].startswith(sid+'__') for sid in changed)]
        results = {}; unavailable = {}
        for name, output in run['snapshot']['public_outputs'].items():
            source_step=output['binding'].get('step',{}).get('id')
            try: results[name] = {'value':self.service.media.bind(value_for(output['binding'],run),('preset',run_id),('owner',self.store.owner_id),preserve_filename=True),
                                 'schema':output['schema'],'run_id':run_id,'process_id':run['snapshot']['process_id'],'version':run['snapshot']['process_version'],
                                 'stale':source_step in stale_steps,'current_draft_revision':current['draft_revision']}
            except KeyError: unavailable[name] = 'The producer has no confirmed successful result.'
        return {'run_id':run_id,'state':run['state'],'end_confirmed':run['end_confirmed'],'outputs':results,'unavailable':unavailable,'view_manifest_version':1,
                'stale_steps':stale_steps,'current_saved_version':current['saved_version']}

    def cancel(self, run_id): self.run(run_id); return self.studio.cancel(run_id)

    def presentation(self,run_id,offset=0,limit=12):
        from .result_presentation import present
        return present(self,run_id,offset,limit)

    def workspace(self,run_id):
        from .result_presentation import workspace
        return workspace(self,run_id)

    def retry(self, run_id, body):
        self._mutation(); request = {'action':'retry','run_id':run_id,'body':body}; operation=body.get('operation_id')
        with self.lock, self.studio.lock:
            with self.store.transaction() as c:
                prior = self._receipt(operation,request,c)
            if prior: return self.run(run_id)
            from .process_runtime import retry
            result = retry(self.studio,self.run(run_id),body,commit=False)
            with self.store.transaction() as c:
                self.studio.write('studio-run/'+run_id,result,c)
                self._record(operation,request,{'id':run_id},c)
            self.studio.active.add(run_id); self.service.scheduler.wake()
            return result
