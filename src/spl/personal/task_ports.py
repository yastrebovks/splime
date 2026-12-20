"""Purpose evidence comes from the approved version, never a coincident literal."""
import ast
from .validation import digest
from .task_conditions import conflict, identity, same, validate, public

def variable(node):
    return node.id if isinstance(node,ast.Name) else None


def outputs(nodes,expr):
    """Follow a single assignment into a directly returned component."""
    aliases={variable(n.targets[0]) for n in nodes if isinstance(n,ast.Assign)
             and len(n.targets)==1 and n.value is expr}
    def matches(v):return v is expr or variable(v) is not None and variable(v) in aliases
    for node in nodes:
        if not isinstance(node,ast.Return):continue
        v=node.value
        if matches(v):yield 'result'
        if isinstance(v,ast.Dict):
            for k,val in zip(v.keys,v.values):
                if matches(val) and isinstance(k,ast.Constant) and isinstance(k.value,str):yield k.value
        if isinstance(v,ast.Call) and variable(v.func)=='dict':
            for kv in v.keywords:
                if kv.arg and matches(kv.value):yield kv.arg
        if isinstance(v,(ast.List,ast.Tuple)):
            for index,val in enumerate(v.elts):
                if matches(val):yield str(index)


def population(local,name):
    assignments={variable(x.targets[0]):x.value for x in local if isinstance(x,ast.Assign) and len(x.targets)==1}
    value=assignments.get(name)
    if isinstance(value,ast.ListComp) and len(value.generators)==1:
        source=value.generators[0]
        predicate=selector(source) if variable(value.elt)==variable(source.target) else None
        return dict(**({'selector':predicate} if predicate else {}),population='filtered' if source.ifs else 'all',collection=name,
                    upstream=variable(source.iter),selection=digest(ast.dump(value)))
    if isinstance(value,ast.Call) and variable(value.func)=='list' and len(value.args)==1:
        return dict(population='all',collection=name,selection=digest(ast.dump(value.args[0])))
    return dict(population='input' if value is None else 'unknown',collection=name)


def inspect_ports(item):
    """Recognize only direct collection-size guards and simple row comparisons."""
    source=item.get('source','')
    if not source or len(source)>131072:return {}
    try:tree=ast.parse(source)
    except (ValueError,SyntaxError,RecursionError):return {}
    fn=next((f for f in tree.body if isinstance(f,ast.FunctionDef) and f.name==item['entrypoint']),None)
    if fn is None:return {}
    imports=[s for s in tree.body if isinstance(s,ast.ImportFrom) and s.module=='splime_task'
             and not s.level and len(s.names)==1 and s.names[0].name=='client']
    if len(imports)==1 and all(isinstance(s,(ast.ImportFrom,ast.Import,ast.FunctionDef)) for s in tree.body):
        alias=imports[0].names[0].asname or 'client'
        if not any((isinstance(n,ast.alias) and n is not imports[0].names[0] and (n.asname or n.name)==alias)
                   or (isinstance(n,ast.FunctionDef) and n.name==alias) for n in ast.walk(tree)):
            fn.body.insert(int(ast.get_docstring(fn,clean=False) is not None),imports[0])
    args={a.arg for a in fn.args.args}
    def length(x):
        return isinstance(x,ast.Call) and variable(x.func)=='len' and len(x.args)==1 and variable(x.args[0])
    result={}
    from .task_lineage import readers,complete_reader
    files=sorted(set(readers(fn)))
    if files:result['$files']=dict(subject='attachment',names=files,complete=complete_reader(fn,files))
    if files:
        from .task_lineage import file_kinds
        result['$files']['formats']=file_kinds(fn,files)
    if files and complete_reader(fn,files,reference=True):result['$files']['table']=True
    from .task_shapes import contract
    shape=contract(fn)
    if shape:result['$contract']=dict(subject='structure',**shape)
    scalar=measurement(fn,args)
    if scalar:result['$measure']=scalar
    def mark(name,**spec):
        if name in args:
            if name in result and result[name]!=spec:spec={'subject':'conflict'}
            result[name]=spec
    for scope in [fn,*[n for n in fn.body if isinstance(n,ast.FunctionDef)]]:
        nodes=[n for n in scope.body if not isinstance(n,ast.FunctionDef)]
        local=[n for node in nodes for n in ast.walk(node)]
        if any(isinstance(n,ast.Name) and isinstance(n.ctx,ast.Store) and n.id in args|{'len'} for n in local):continue
        if scope!=fn and any(a.arg in args for a in scope.args.args):continue
        aliases={variable(n.targets[0]) for n in nodes if isinstance(n,ast.Assign) and len(n.targets)==1 and length(n.value)}
        aliases={a for a in aliases if a and sum(isinstance(n,ast.Name) and n.id==a and isinstance(n.ctx,ast.Store) for n in local)==1}
        counts={variable(n.targets[0]):variable(n.value.args[0]) for n in nodes if isinstance(n,ast.Assign)
                and len(n.targets)==1 and variable(n.targets[0]) in aliases}
        for n in local:
            if isinstance(n,ast.Subscript) and isinstance(n.slice,ast.Slice) and n.slice.lower is None:
                parts=list(outputs(nodes,n))
                if len(parts)==1:mark(variable(n.slice.upper),subject='length',result=parts[0],collection=variable(n.value))
            if isinstance(n,ast.FormattedValue) and isinstance(n.format_spec,ast.JoinedStr):
                pattern=n.format_spec.values
                if (len(pattern)==3 and isinstance(pattern[0],ast.Constant) and pattern[0].value=='.'
                        and isinstance(pattern[1],ast.FormattedValue) and isinstance(pattern[2],ast.Constant)
                        and pattern[2].value in ('f','%')):
                    import re
                    component=None
                    for parent in local:
                        if not isinstance(parent,ast.JoinedStr) or n not in parent.values:continue
                        index=parent.values.index(n)
                        if index and isinstance(parent.values[index-1],ast.Constant):
                            match=re.search(r'([\w.-]+)\s*$',parent.values[index-1].value)
                            if match:component=match[1]
                    mark(variable(pattern[1].value),subject='presentation.decimals',**({'result':component} if component else {}))
            if isinstance(n,(ast.If,ast.IfExp)) and isinstance(n.test,ast.Compare) and len(n.test.ops)==1:
                test=n.test
                if not (length(test.left) or variable(test.left) in aliases):continue
                early=isinstance(n,ast.If) and len(n.body)==1 and isinstance(n.body[0],ast.Return) and isinstance(n.body[0].value,ast.Constant) and (n.body[0].value.value is None or isinstance(n.body[0].value.value,str)) and isinstance(test.ops[0],ast.Lt)
                absent=isinstance(n,ast.IfExp) and isinstance(n.orelse,ast.Constant) and n.orelse.value is None and isinstance(test.ops[0],ast.GtE)
                if not (early or absent):continue
                bound=test.comparators[0]
                collection=variable(test.left.args[0]) if length(test.left) else counts[variable(test.left)]
                parts=list(outputs(nodes,n)) if absent else ['result']
                uses=n.body if absent else nodes[-1]
                direct=any(variable(x)==collection for x in ast.walk(uses))
                spec=dict(subject='count',unit='count',operator='lt',effect='suppress',
                          result=parts[0] if len(parts)==1 else None,direct=direct,**population(local,collection))
                if spec.get('selector'):
                    # The selected rows guard visibility. The measure still consumes the full collection.
                    spec['direct']=any(variable(x)==spec['upstream'] for x in ast.walk(uses)) and not direct
                if isinstance(bound,ast.Constant):result['$fixed'+str(len(result))]=dict(spec,value=bound.value)
                else:mark(variable(bound),**spec)
            if isinstance(n,ast.comprehension):
                for guard in n.ifs:
                    if not isinstance(guard,ast.Compare) or len(guard.ops)!=1:continue
                    op={ast.Lt:'lt',ast.LtE:'le',ast.Gt:'gt',ast.GtE:'ge'}.get(type(guard.ops[0]))
                    cols=[x.slice.value for x in ast.walk(guard.left) if isinstance(x,ast.Subscript)
                          and variable(x.value)==variable(n.target) and isinstance(x.slice,ast.Constant)]
                    if op and len(cols)==1 and isinstance(cols[0],str):
                        mark(variable(guard.comparators[0]),subject='column',column=cols[0],operator=op,effect='include')
            if isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.value,ast.Subscript) and isinstance(n.value.value,ast.Dict):
                d=n.value.value
                if not d.keys or not all(isinstance(k,ast.Constant) and k.value in ('lt','le','gt','ge','eq','ne') and isinstance(v,ast.Attribute) and variable(v.value)=='operator' and v.attr==k.value for k,v in zip(d.keys,d.values)):continue
                for x in local:
                    if isinstance(x,ast.Call) and variable(x.func)==variable(n.targets[0]) and len(x.args)==2 and any(isinstance(y,ast.Subscript) for y in ast.walk(x.args[0])):
                        mark(variable(n.value.slice),subject='comparison',part='operator',allowed=[k.value for k in d.keys])
                        mark(variable(x.args[1]),subject='comparison',part='value')
    # Literal field reads are negative evidence when the requested field is absent.
    columns=sorted({x.slice.value for x in ast.walk(fn) if isinstance(x,ast.Subscript)
                    and isinstance(x.slice,ast.Constant) and isinstance(x.slice.value,str) and len(x.slice.value)<=128})
    if columns:result['$reads']=dict(subject='fields',columns=columns)
    return result


def supports_output(operation,guard):
    if not guard:return True
    if guard.get('method'):
        spec=operation.get('port_purposes',{}).get('$measure',{})
        return (operation['kind']=='function' and spec.get('method')==guard['method']
                and [spec.get('field')]==guard['fields'] and bool(spec.get('argument')))
    reads=operation.get('port_purposes',{}).get('$reads',{}).get('columns',[])
    if operation['kind']!='function':return True
    return not guard.get('fields') or set(guard['fields'])<=set(reads)


def purpose(p,op,name,part='value'):
    specs=op.get('port_purposes',{})
    spec=specs.get(name)
    if p.get('subject')=='presentation.decimals':
        return 'contract' if spec and spec['subject']=='presentation.decimals' and spec.get('result')==p.get('result') else 'conflict'
    if not spec:
        if p.get('subject')=='count' or p['id']=='group_rule' or p.get('result'):return 'conflict'
        return 'unknown'
    if spec.get('part','value')!=part or spec['subject']=='conflict':return 'conflict'
    if spec.get('operator') and p.get('operator')!=spec['operator']:return 'conflict'
    if spec.get('effect') and p.get('effect')!=spec['effect']:return 'conflict'
    if spec.get('unit') and p.get('unit')!=spec['unit']:return 'conflict'
    if 'allowed' in spec and p.get('operator') not in spec['allowed']:return 'conflict'
    if p.get('subject')=='count' or p['id']=='group_rule':
        if spec['subject']!='count':return 'conflict'
        if p.get('selector') and spec.get('selector')!={k:v for k,v in p['selector'].items() if k!='source'}:return 'conflict'
        if 'direct' not in spec:return 'unknown'
        if not spec['direct'] or not spec['result'] or spec['population']=='unknown':return 'conflict'
        if p.get('result') and spec['result']!=p['result']:return 'conflict'
        if p.get('population') and spec['population']!=p['population']:return 'conflict'
        if not p.get('population') and spec['population']=='filtered' and spec.get('upstream'):return 'conflict'
        others=[s for k,s in specs.items() if k!=name and s['subject']=='count']
        if others and not p.get('result'):
            if p['id']!='group_rule' or spec['population']!='all':return 'conflict'
            if not all(s.get('upstream')==spec['collection'] and s['population']=='filtered' for s in others):return 'conflict'
        return 'contract'
    if p.get('result') and p['result']!=spec.get('result'):return 'conflict'
    if spec['subject']=='length':
        return 'contract' if p.get('result') and p.get('subject')=='length' else 'unknown'
    if spec['subject']=='presentation.decimals':return 'conflict'
    if spec['subject']=='count':return 'conflict'
    if spec['subject']=='comparison' and p.get('operator_input') or spec['subject']=='comparison' and any(x.get('part')=='operator' for x in p['consumers']):return 'contract'
    if spec['subject']=='column' and p.get('subject'):
        return 'contract' if p['subject']==spec.get('column') else 'conflict'
    return 'unknown'


def verify(records,step,operation,*,selected=(),record=False):
    sid=step['id']
    for p in records:
        for link in p['consumers']:
            if link['step']!=sid:continue
            name=link['input']
            part=link.get('part','value')
            basis=purpose(p,operation,name,part)
            pin=dict(step=sid,input=name,part=part,operation=identity(step),
                     source=operation.get('definition_identity',{}).get('source_digest'))
            prior=next((e for e in p.get('evidence',[]) if e['step']==sid and e['input']==name),None)
            if not prior or 'schema' in prior:
                spec=operation.get('port_purposes',{}).get(name,{})
                pin.update(schema=digest([operation.get('inputs'),operation.get('outputs')]),purpose=spec,
                           result=p.get('result') or spec.get('result'),population=p.get('population') or spec.get('population'))
            if prior and any(prior.get(k)!=v for k,v in pin.items()):conflict(p['id'],name)
            if basis=='unknown' and not p.get('operator') and not p.get('effect') and not p.get('subject'):
                basis='scalar'
            if basis=='unknown' and p.get('subject')!='count' and (name in selected or prior and prior['basis']=='owner'):basis='owner'
            if basis in ('unknown','conflict'):conflict(p['id'],name)
            if record and not prior:p.setdefault('evidence',[]).append(dict(pin,basis=basis))


def bind(task,row,operation,selected):
    """Attach only one proven match or the exact source explicitly selected by the owner."""
    records=task.get('conditions',[])
    sid=row['id']
    for p in records:
        if p['scope']!=sid or p['consumers']:continue
        matches=[k for k in operation['inputs']['properties'] if purpose(p,operation,k)=='contract']
        if len(matches)!=1:conflict(p['id'])
        k=matches[0]
        prior=row['bindings'].get(k)
        if prior and not same(prior.get('value'),p['value']):conflict(p['id'],k)
        row['bindings'][k]={'value':p['value']}
        p['consumers'].append(dict(step=sid,input=k))
    # Explicit selection of a new implementation invalidates only this stage's
    # previous evidence. Re-establish every port contract before committing.
    for p in records:
        if p.get('evidence'):
            p['evidence']=[ev for ev in p['evidence'] if ev['step']!=sid or ev['operation']==identity(operation)]
    validate([public(p) for p in records],{r['id'] for r in task['plan']['steps']})
    verify(records,dict(id=sid,**identity(operation)),operation,selected=selected,record=True)
    if 'parameters' in task['plan']:task['plan']['parameters']=[public(p) for p in records]


def check_operations(graph,operations):
    records=graph.get('task_context',{}).get('parameters',[])
    outputs=graph.get('task_context',{}).get('policy',{}).get('outputs',{})
    rows={r['id']:r for r in graph['steps']}
    if set(outputs)-rows.keys():conflict()
    for row in graph['steps']:
        sid=row['id']
        if sid in outputs:
            guard=outputs[sid]
            producers={b['step']['id'] for b in row['bindings'].values() if 'step' in b}
            if sid not in operations or set(guard['inputs'])!=producers or not supports_output(operations[sid],guard):conflict(sid)
            if guard.get('selection'):
                from .task_selection import valid
                if not valid(guard['selection']) or not guard.get('method'):conflict(sid)
            if guard.get('method'):
                spec=operations[sid]['port_purposes']['$measure']
                ref=row['bindings'].get(spec['argument'],{}).get('step',{})
                if [ref.get('id')]!=guard['inputs'] or ref.get('output','result')!='result':conflict(sid)
                if guard.get('destination') and not any(b.get('step',{}).get('id')==sid for b in
                        rows.get(guard['destination'],{}).get('bindings',{}).values()):conflict(sid)
        if records:
            verify(records,row,operations[sid])



def column(node,source):
    if (isinstance(node,ast.Call) and variable(node.func) in ('float','int') and len(node.args)==1
            and not node.keywords):node=node.args[0]
    if (isinstance(node,ast.Subscript) and variable(node.value)==source and
            isinstance(node.slice,ast.Constant) and isinstance(node.slice.value,str)):return node.slice.value


def selector(comp):
    if len(comp.ifs)!=1:return
    test=comp.ifs[0]
    if not isinstance(test,ast.Compare) or len(test.ops)!=1:return
    op={ast.Gt:'gt',ast.GtE:'ge',ast.Lt:'lt',ast.LtE:'le'}.get(type(test.ops[0]))
    field=column(test.left,variable(comp.target))
    n=test.comparators[0]
    if op and field and isinstance(n,ast.Constant) and type(n.value) in (int,float):
        return dict(field=field,operator=op,value=n.value)


def measurement(fn,args):
    """Only direct, unshadowed library calls over one unfiltered source."""
    from .task_measurements import OPERATIONS
    imports={a.asname or a.name:a.name for n in fn.body if isinstance(n,ast.ImportFrom)
             and n.module=='statistics' and not n.level for a in n.names if a.name in OPERATIONS}
    returns=[n.value for n in ast.walk(fn) if isinstance(n,ast.Return)]
    if len(returns)!=1 or not imports:return
    out=returns[0]
    def simple(n):
        return isinstance(n,ast.Call) and len(n.args)==1 and not n.keywords
    if simple(out) and variable(out.func)=='float':out=out.args[0]
    if not simple(out) or variable(out.func) not in imports:return
    op=variable(out.func)
    values=out.args[0]
    stores=[n.id for n in ast.walk(fn) if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Store)]
    if set(stores).intersection(args|{op,'float'}) or args.intersection({op,'float'}):return
    if variable(values):
        definitions=[n.value for n in fn.body if isinstance(n,ast.Assign) and len(n.targets)==1
                     and variable(n.targets[0])==values.id]
        if len(definitions)!=1 or stores.count(values.id)!=1:return
        values=definitions[0]
    if not isinstance(values,(ast.ListComp,ast.GeneratorExp)) or len(values.generators)!=1:return
    comp=values.generators[0]
    if comp.ifs or comp.is_async or not variable(comp.target):return
    field=column(values.elt,variable(comp.target))
    source=comp.iter
    collection=None
    if isinstance(source,ast.Subscript) and isinstance(source.slice,ast.Constant) and isinstance(source.slice.value,str):
        collection=source.slice.value
        source=source.value
    if not field or variable(source) not in args:return
    return dict(subject='measurement',argument=source.id,collection=collection,method=imports[op],field=field)


def measure_result(run,step,saved):
    """Verify the concrete scalar before publication, reuse or descendant dispatch."""
    snapshot=run['snapshot']
    sid=step['id']
    graph=snapshot.get('expanded_graph',snapshot.get('graph',{}))
    guard=graph.get('task_context',{}).get('policy',{}).get('outputs',{}).get(sid,{})
    if not guard.get('method') or saved['state'] not in ('succeeded','reused'):return
    from .task_measurements import calculate
    from .process_runtime import value_for
    import math
    spec=snapshot['process_steps'][sid]['operation']['port_purposes']['$measure']
    lang=snapshot.get('dialogue',{}).get('response_language')
    try:
        source=value_for(step['bindings'][spec['argument']],run)
        if guard.get('selection'):
            from .task_selection import rows_for,prove
            rows=rows_for(source,spec,guard['selection'])
            prove(run,step,saved,rows,spec)
        else:rows=source[spec['collection']] if spec['collection'] is not None else source
        if not isinstance(rows,list) or not rows:raise ValueError('collection')
        values=[float(row[guard['fields'][0]]) for row in rows]
        if not all(map(math.isfinite,values)):raise ValueError('values')
        expected=calculate(guard['method'],values)
        result=saved['result']
        if type(result) in (int,float) and math.isfinite(result) and result==expected:
            saved['verified_output']=dict(method=guard['method'],field=spec['field'],count=len(values))
            return
        if type(result) in (int,float) and math.isfinite(result):saved['comparison']=dict(expected=expected,actual=result)
        code='task_output_mismatch'
        msg=('Результат расходится с проверочным расчётом. Зависимые шаги остановлены.' if lang=='ru'
             else 'The result differs from the independent check. Dependent steps were stopped.')
    except (KeyError,ValueError,TypeError,ArithmeticError,IndexError):
        code='task_output_unverified'
        msg=('Не удалось проверить результат по исходным записям. Проверьте поле и значения.' if lang=='ru'
             else 'Could not verify the result. Check the source field and values.')
    saved.update(state='failed',error_code=code,error=msg,end_confirmed=True)
    run['error']=msg
