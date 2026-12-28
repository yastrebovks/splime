"""Versioned Personal projection of SDK's acyclic Pipeline, never an executor.

Bindings and operation definitions retain Studio's contracts. The SDK bridge is
explicitly tagged: arbitrary host Python and remote transports are not imported
as approved Personal code merely because they are valid SDK nodes.
"""
from copy import deepcopy
import json
import re
from uuid import UUID, uuid5, NAMESPACE_URL

from spl.recipe_contract import compatible_types
from .studio_presets import fail, field_schema, checked_field_schema, valid_value
from .validation import digest

FORMAT = 'spl.personal.process.v1'
KINDS = {'mcp', 'function', 'agent', 'native', 'text', 'process'}
NAME = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')


def named(value, field):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        fail('Use a stable name with letters, numbers and underscores.', field, code='process_invalid')
    return value


def empty_graph():
    return {'schema_version': 1, 'fields': [], 'steps': [], 'outputs': {},
            'budgets': {'seconds': 900, 'tokens': 65536, 'calls': 32}}


def binding(value, field='bindings'):
    if not isinstance(value, dict) or len(value) != 1 or next(iter(value), None) not in {'field', 'value', 'step'}:
        fail('Choose one input, fixed value or step output.', field, code='process_invalid')
    if 'field' in value: named(value['field'], field)
    if 'step' in value:
        source = value['step']
        if not isinstance(source, dict) or set(source) - {'id', 'output'} or 'id' not in source:
            fail('Choose a named step output.', field, code='process_invalid')
        named(source['id'], field); named(source.get('output', 'result'), field)
    return deepcopy(value)


def source_schema(value, fields, operations):
    if 'value' in value: return None
    if 'field' in value:
        if value['field'] not in fields: fail('This public input is unavailable.', 'bindings', code='process_port_missing')
        return field_schema(fields[value['field']])
    source = value['step']; operation = operations.get(source['id'])
    if not operation: fail('This step output is unavailable.', 'bindings', code='process_port_missing')
    port = source.get('output', 'result')
    if port not in operation['outputs']: fail('This output port is unavailable.', 'bindings', code='process_port_missing')
    return operation['outputs'][port]


def checked_assignment(value, target, fields, operations, field):
    binding(value, field)
    if 'value' in value:
        if not valid_value(target, value['value']): fail('The fixed value does not match this input schema.', field, code='process_schema_mismatch')
    else:
        actual = source_schema(value, fields, operations)
        # An undeclared source is not proof of compatibility, even with an
        # undeclared destination. Explicit JSON serialization is a typed port.
        if not actual or not target or not compatible_types(actual, target):
            fail('The source schema does not prove compatibility. Declare a schema or use an explicit conversion Function.', field, code='process_schema_mismatch')


def checked_graph(raw, describe, resolve, *, stack=(), namespace='root'):
    if not isinstance(raw, dict) or raw.get('schema_version') != 1:
        fail('Choose process schema version 1.', 'graph', code='process_version_unsupported')
    if set(raw) - {'schema_version', 'fields', 'steps', 'outputs', 'budgets','task_context'}:
        fail('Unsupported process setting.', 'graph', code='process_invalid')
    graph = deepcopy(raw); graph.setdefault('fields', []); graph.setdefault('steps', []); graph.setdefault('outputs', {})
    graph.setdefault('budgets', empty_graph()['budgets'])
    if not isinstance(graph['fields'], list) or not isinstance(graph['steps'], list) or not isinstance(graph['outputs'], dict):
        fail('Provide public inputs, steps and named outputs.', code='process_invalid')
    fields = {}
    for field in graph['fields']:
        if not isinstance(field, dict): fail('Provide a named input field.', 'fields', code='process_invalid')
        key = named(field.get('id'), 'fields')
        if key in fields: fail('Public input names must be unique.', 'fields', code='process_invalid')
        if field.get('type') not in {'text', 'multiline', 'file', 'files', 'number', 'choice', 'boolean'} or not isinstance(field.get('label'), str):
            fail('Choose an input type and label.', 'fields', code='process_invalid')
        if field.get('type')=='choice' and (not isinstance(field.get('choices'),list) or not field['choices'] or any(not isinstance(v,str) for v in field['choices'])):
            fail('Declare the available choices.', 'fields.'+key, code='process_invalid')
        if 'file_contract' in field:
            from .process_inputs import checked_contract
            if field['type']!='file':fail('File requirements belong to a single file input.',code='process_file_contract')
            checked_contract(field['file_contract'])
        checked_field_schema(field_schema(field))
        if 'default' in field and (field['type'] in {'file','files'} or not valid_value(field_schema(field),field['default'])):
            fail('Use a compatible value default. File inputs are selected per run, not permanent grants.', 'fields.'+key, code='process_invalid')
        fields[key] = field
    for key in ('seconds', 'tokens', 'calls'):
        if type(graph['budgets'].get(key)) is not int or graph['budgets'][key] < 1:
            fail('Set a positive '+key+' budget.', 'budgets.'+key, code='process_invalid')
    operations = {}; by_id = {}
    for step in graph['steps']:
        if not isinstance(step, dict) or step.get('kind') not in KINDS: fail('Choose a supported operation.', 'steps', code='process_invalid')
        sid = named(step.get('id'), 'steps')
        if sid in by_id: fail('Each step instance needs its own name.', 'steps', code='process_invalid')
        by_id[sid] = step
        if step['kind'] == 'process':
            key = (step.get('entity'), step.get('version'))
            if key in stack: fail('Recursive process references cannot run.', 'steps.'+sid, code='process_recursion')
            child = resolve(*key)
            child_graph = checked_graph(child['graph'], describe, resolve, stack=(*stack, key), namespace=namespace+'__'+sid)['graph']
            operations[sid] = {'kind':'process','file_ports':[f['id'] for f in child_graph['fields'] if f['type']=='file'],'inputs': {'type':'object', 'properties':{f['id']:field_schema(f) for f in child_graph['fields']},
                                         'required':[f['id'] for f in child_graph['fields'] if f.get('required')], 'additionalProperties':False},
                               'outputs':{k:v['schema'] for k,v in child_graph['outputs'].items()}, 'process_graph':child_graph}
        else:
            operations[sid] = describe(step)
            step.setdefault('version', operations[sid]['version'])
        replay = step.setdefault('reuse', 'never')
        if replay not in {'never', 'pure', 'snapshot'}: fail('Choose an explicit reuse policy.', 'steps.'+sid+'.reuse', code='process_invalid')
        if step['kind']=='mcp' and replay!='never':
            fail('External calls need a fresh approval.', 'steps.'+sid+'.reuse', code='process_reuse_unsafe')
        if replay == 'pure' and (step['kind'] != 'function' or operations[sid].get('side_effects', True) or operations[sid].get('model_access')):
            fail('Pure reuse requires an explicitly selected Function without side effects or model access.', 'steps.'+sid+'.reuse', code='process_reuse_unsafe')
    dependencies = {}
    for sid, step in by_id.items():
        operation = operations[sid]; schema = operation['inputs']; bindings = step.setdefault('bindings', {})
        if not isinstance(bindings, dict): fail('Provide named input bindings.', 'steps.'+sid, code='process_invalid')
        missing = set(schema.get('required', [])) - set(bindings)
        if missing: fail('Bind required input '+sorted(missing)[0]+'.', 'steps.'+sid+'.bindings', code='process_input_missing')
        deps = set()
        for target, value in bindings.items():
            if step['kind']!='mcp':named(target, 'bindings')
            if target not in schema.get('properties', {}): fail('This input port is unavailable.', 'steps.'+sid+'.bindings.'+target, code='process_port_missing')
            checked_assignment(value, schema['properties'][target], fields, operations, 'steps.'+sid+'.bindings.'+target)
            if 'step' in value: deps.add(value['step']['id'])
        if 'when' in step:
            checked_assignment(step['when'], {'type':'boolean'}, fields, operations, 'steps.'+sid+'.when')
            if 'step' in step['when']: deps.add(step['when']['step']['id'])
        dependencies[sid] = sorted(deps)
    order = []; remaining = set(by_id)
    while remaining:
        ready = [s for s in by_id if s in remaining and not (set(dependencies[s]) & remaining)]
        if not ready: fail('The process contains a dependency cycle.', 'steps', code='process_cycle')
        order.extend(ready); remaining.difference_update(ready)
    for name, output in graph['outputs'].items():
        named(name, 'outputs')
        if not isinstance(output, dict) or set(output) != {'schema', 'binding'}: fail('Declare an output schema and binding.', 'outputs.'+name, code='process_invalid')
        checked_field_schema(output['schema']); checked_assignment(output['binding'], output['schema'], fields, operations, 'outputs.'+name)
    if 'task_context' in graph:
        from .task_requirements import check_graph
        check_graph(graph)
        from .task_lineage import check_graph as verify_sources
        verify_sources(graph,operations)
    if graph.get('task_context',{}).get('parameters') or graph.get('task_context',{}).get('policy',{}).get('outputs'):
        from .task_ports import check_operations
        check_operations(graph,operations)
    return {'graph': graph, 'operations': operations, 'dependencies': dependencies, 'order': order}


MAX_PARALLELISM = 4


def can_overlap(operation):
    """One rule for both the UI hint and dispatch of a pinned operation."""
    return (operation['kind'] == 'function' and operation.get('available', True)
            and operation.get('side_effects') is False and not operation.get('model_access'))


def branch_limit(plan):
    """Width of eligible steps in the expanded DAG, capped at the run limit.

    Dependencies through exclusive operations still count. Compute a minimum
    chain cover by incremental bipartite matching on the transitive closure.
    Runtime guards, cache hits and admission can reduce actual concurrency.
    """
    ancestors = {}
    matched = {}
    width = 0
    for sid in plan['order']:
        prior = set()
        for dep in plan['dependencies'][sid]:
            prior.update(ancestors[dep])
            if can_overlap(plan['operations'][dep]):
                prior.add(dep)
        ancestors[sid] = prior
        if not can_overlap(plan['operations'][sid]):
            continue
        # Extend a chain, moving its tail along an alternating path if needed.
        todo = [sid]
        previous = {sid: None}
        while todo:
            tail = todo.pop()
            free = ancestors[tail] - matched.keys()
            if free:
                head = next(iter(free))
                while True:
                    matched[head] = tail
                    if tail == sid:
                        break
                    head, tail = previous[tail]
                break
            for head in ancestors[tail]:
                other = matched[head]
                if other not in previous:
                    previous[other] = (head, tail)
                    todo.append(other)
        else:
            width += 1
            if width == MAX_PARALLELISM:
                break
    return max(1, width)


def expand_graph(checked, describe, resolve, *, namespace='root'):
    """Inline immutable child definitions, replacing their public port bindings."""
    graph = checked['graph']; expanded = []; public = {}; provenance = {}; inherited=[]; children={}
    def mapped(value, local_outputs, prefix='', public_inputs=None):
        if 'field' in value and public_inputs is not None:
            return deepcopy(public_inputs.get(value['field'], value))
        if 'step' in value:
            source = value['step']; port = source.get('output', 'result')
            if source['id'] in local_outputs: return deepcopy(local_outputs[source['id']][port])
            return {'step':{'id':prefix+source['id'], 'output':port}}
        return deepcopy(value)
    def visit(plan, prefix, inputs, scope):
        local_outputs = {}; result = []
        for sid in plan['order']:
            step = next(s for s in plan['graph']['steps'] if s['id'] == sid)
            actual = {k:mapped(v, local_outputs, prefix, inputs) for k,v in step['bindings'].items()}
            if step['kind'] == 'process':
                child = plan['operations'][sid]['process_graph']
                children[prefix+sid+'__']=child
                child_plan = checked_graph(child, describe, resolve)
                child_inputs = {f['id']:(actual[f['id']] if f['id'] in actual else {'value':deepcopy(f['default'])}) for f in child['fields'] if f['id'] in actual or 'default' in f}
                for field in child['fields']:
                    if 'file_contract' not in field or field['id'] not in actual:continue
                    source=actual[field['id']]
                    if 'field' not in source:
                        fail('Connect the checked file to a public file input.',code='process_file_contract')
                    inherited.append({**field,'id':source['field']})
                child_steps, child_outputs = visit(child_plan, prefix+sid+'__', child_inputs, scope+[{'entity':step['entity'], 'version':step['version'], 'instance':prefix+sid}])
                if 'when' in step:
                    fail('Put a boolean guard on the effectful child steps, or expose the guard as a child input.', 'steps.'+sid+'.when', code='process_composite_guard')
                result.extend(child_steps); local_outputs[sid] = child_outputs
            else:
                saved = deepcopy(step); saved['id'] = prefix+sid; saved['bindings'] = actual
                if 'when' in step: saved['when'] = mapped(step['when'], local_outputs, prefix, inputs)
                result.append(saved); provenance[saved['id']] = {'instance_scope':namespace+'__'+saved['id'], 'definitions':deepcopy(scope)}
        outputs = {name:mapped(spec['binding'], local_outputs, prefix, inputs) for name,spec in plan['graph']['outputs'].items()}
        return result, outputs
    expanded, public = visit(checked, '', None, [])
    flat = {**deepcopy(graph), 'steps':expanded, 'outputs':{k:{'schema':v['schema'], 'binding':public[k]} for k,v in graph['outputs'].items()}}
    from .task_conditions import expanded_contract
    expanded_contract(graph,flat,children)
    result = checked_graph(flat, describe, resolve)
    result['provenance'] = provenance
    result['file_checks']=inherited
    return result


def to_pipeline(graph, describe, resolve, *, namespace='root'):
    """Build a real SDK Pipeline without importing or executing owner source."""
    from spl.core.entities.node import InputPort, OutputPort, NodeInputRef, NodeOutputRef
    from spl.core.entities.node_remote import NodeRemote
    from spl.core.entities.pipeline import Pipeline
    from spl.core.entities.scalar import Scalar
    plan = expand_graph(checked_graph(graph, describe, resolve), describe, resolve, namespace=namespace)
    flat = plan['graph']; nodes = {}; tags = {}; links = set()
    for step in flat['steps']:
        operation = plan['operations'][step['id']]
        node = NodeRemote(name='personal/'+step['kind']+'/'+str(step.get('entity', step.get('profile', step.get('task', 'text')))),
                          version=str(operation.get('version', step.get('version', 1))),
                          inputs=[InputPort(k, json.dumps(v, sort_keys=True), None) for k,v in operation['inputs']['properties'].items()],
                          outputs=[OutputPort(k, json.dumps(v, sort_keys=True)) for k,v in operation['outputs'].items()],
                          uuid=uuid5(NAMESPACE_URL, FORMAT+'/'+namespace+'/'+step['id']))
        nodes[step['id']] = node
        tags[str(node.uuid)] = {'runtime':'personal', 'spl.personal.process.version':'1',
                                'spl.personal.process.step':json.dumps(step, sort_keys=True),
                                'spl.personal.process.header':json.dumps({k:v for k,v in flat.items() if k != 'steps'}, sort_keys=True)}
    for step in flat['steps']:
        for target, value in step['bindings'].items():
            source = NodeOutputRef(nodes[value['step']['id']], nodes[value['step']['id']].get_output_port(value['step'].get('output', 'result'))) if 'step' in value else Scalar(deepcopy(value))
            links.add((NodeInputRef(nodes[step['id']], nodes[step['id']].get_input_port(target)), source))
    return Pipeline(name='Personal process', nodes=set(nodes.values()), links=links, aliases=nodes, tags=tags)


def from_pipeline(pipeline):
    """Read the tagged bridge; reject edits whose metadata no longer matches IO."""
    from spl.core.entities.node import NodeOutputRef
    from spl.core.entities.scalar import Scalar
    from spl.core.entities.node_remote import NodeRemote
    steps = {}; headers = []; id_by_node = {}
    for node in pipeline.nodes:
        tag = pipeline.tags.get(str(node.uuid), {})
        if not isinstance(node, NodeRemote) or tag.get('spl.personal.process.version') != '1':
            fail('This SDK node needs an approved Personal operation adapter. Arbitrary Python and remote nodes were not executed.', code='process_sdk_adapter_missing')
        try: step = json.loads(tag['spl.personal.process.step']); header = json.loads(tag['spl.personal.process.header'])
        except (KeyError, ValueError, TypeError): fail('The SDK bridge metadata is invalid.', code='process_sdk_invalid')
        expected_name='personal/'+step['kind']+'/'+str(step.get('entity',step.get('profile',step.get('task','text'))))
        if node.url or node.name!=expected_name or node.version!=str(step.get('version',1)) or tag.get('runtime')!='personal':
            fail('The SDK runtime or operation identity changed. Select a supported Personal operation explicitly.',code='process_sdk_adapter_missing')
        if step['id'] in steps: fail('SDK instance identities must be unique.', code='process_sdk_invalid')
        steps[step['id']] = step; headers.append(header); id_by_node[node] = step['id']
        step['bindings'] = {}
    if not headers or any(h != headers[0] for h in headers): fail('The SDK process header is missing or inconsistent.', code='process_sdk_invalid')
    for target, source in pipeline.links:
        if target.node not in id_by_node: fail('The SDK link target is unavailable.', code='process_sdk_invalid')
        if isinstance(source, NodeOutputRef):
            value = {'step':{'id':id_by_node[source.node], 'output':source.port.name}}
        elif isinstance(source, Scalar): value = binding(source.value)
        else: fail('This SDK edge requires an explicit Personal adapter.', code='process_sdk_adapter_missing')
        steps[id_by_node[target.node]]['bindings'][target.port.name] = value
    return {**headers[0], 'steps':list(steps.values())}


def affected(old, new):
    """Changed instance identities plus transitive data/guard consumers."""
    before = {s['id']:s for s in old['steps']}; after = {s['id']:s for s in new['steps']}
    changed = {sid for sid in set(before)|set(after) if before.get(sid) != after.get(sid)}
    from .task_conditions import signature
    old_fields={f['id']:f for f in old['fields']}
    new_fields={f['id']:f for f in new['fields']}
    for sid,row in after.items():
        if sid not in before or signature(old,before[sid])!=signature(new,row):changed.add(sid)
        if any('field' in b and old_fields.get(b['field'])!=new_fields.get(b['field'])
               for b in [*row.get('bindings',{}).values(),row.get('when',{})]):changed.add(sid)
    while True:
        more = {s['id'] for s in new['steps'] if any('step' in b and b['step']['id'] in changed for b in [*s.get('bindings', {}).values(), *([s['when']] if 'when' in s else [])])}
        if more <= changed: return sorted(changed)
        changed.update(more)
