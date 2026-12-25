"""Conservative source contracts for task operations. Plain Studio graphs stay independent."""
import ast

DATA_ROLES={'prepare','train','evaluate','compute','compare','chart','report'}


def _loads(node):
    return {n.id for n in ast.walk(node) if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Load)}


def _archive_reads(fn,source,handle):
    # A reader may wrap the opened handle in ZipFile and decode worksheets
    # through a local helper. Require a real read and a path to the return.
    if not isinstance(source,ast.With) or not any(isinstance(n,ast.ImportFrom) and n.module=='zipfile'
            and any(a.name=='ZipFile' and not a.asname for a in n.names) for n in fn.body):return set(),set()
    archives=set()
    for item in source.items:
        expr=item.context_expr
        if (isinstance(expr,ast.Call) and isinstance(expr.func,ast.Name) and expr.func.id=='ZipFile'
                and len(expr.args)==1 and isinstance(expr.args[0],ast.Name) and expr.args[0].id==handle
                and isinstance(item.optional_vars,ast.Name) and not expr.keywords):
            archives.add(item.optional_vars.id)
    helpers={n.name for n in source.body if isinstance(n,ast.FunctionDef) and
             any(_feeds_result(n,n,book) for book in archives)}
    return archives,helpers


def _feeds_result(fn,source,handle=None):
    """Backward slice through direct assignments and loops, excluding metadata access."""
    needed=set()
    archives,helpers=_archive_reads(fn,source,handle) if handle else (set(),set())
    def visit(block):
        for stmt in reversed(block):
            if isinstance(stmt,ast.With):
                if visit(stmt.body):return True
                continue
            if isinstance(stmt,ast.Return):
                relevant=True
            else:
                stores={n.id for n in ast.walk(stmt) if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Store)}
                relevant=bool(needed & stores) or any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
                    and isinstance(n.func.value,ast.Name) and n.func.value.id in needed and
                    n.func.attr in ('append','extend','update','add') for n in ast.walk(stmt))
                if isinstance(stmt,ast.Assign):needed.difference_update(t.id for t in stmt.targets if isinstance(t,ast.Name))
            if not relevant:continue
            if stmt is source and not handle:return True
            if handle and stmt in source.body and (archives or helpers):
                for node in ast.walk(stmt):
                    if not isinstance(node,ast.Call):continue
                    function=node.func
                    if isinstance(function,ast.Name) and function.id in helpers:return True
                    if (isinstance(function,ast.Attribute) and function.attr=='read' and
                            isinstance(function.value,ast.Name) and function.value.id in archives):return True
            if handle and stmt in source.body and handle in _loads(stmt):
                for node in ast.walk(stmt):
                    if isinstance(node,(ast.For,ast.comprehension)) and isinstance(node.iter,ast.Name) and node.iter.id==handle:return True
                    if not isinstance(node,ast.Call):continue
                    f=node.func
                    if isinstance(f,ast.Attribute) and isinstance(f.value,ast.Name) and f.value.id==handle and f.attr in ('read','readline','readlines','readinto'):return True
                    if getattr(f,'attr',getattr(f,'id',None)) in ('reader','DictReader','load','list','next','enumerate','read_csv','load_workbook') and node.args and isinstance(node.args[0],ast.Name) and node.args[0].id==handle:return True
            needed.update(_loads(stmt))
        return False
    return visit(fn.body)


def readers(fn):
    """Recognize the explicit SDK adapter only. Unknown Python is not a file contract."""
    clients={a.asname or a.name for n in fn.body if isinstance(n,ast.ImportFrom)
             and n.module=='splime_task' and not n.level for a in n.names if a.name=='client'}
    args={a.arg for a in fn.args.args}
    stores={x.id for x in ast.walk(fn) if isinstance(x,ast.Name) and not isinstance(x.ctx,ast.Load)}
    clients-=args|stores
    for stmt in fn.body:
        if isinstance(stmt,ast.Raise):break
        if isinstance(stmt,(ast.Assign,ast.Return,ast.For)):
            value=stmt.iter if isinstance(stmt,ast.For) else stmt.value
            # Do not infer a usable reader from an unevaluated branch or
            # an arbitrary nested call. Only direct access and list(rows).
            if isinstance(stmt,ast.Return) and isinstance(value,ast.Dict) and len(value.values)==1:
                value=value.values[0]
            calls=[value]
            if (isinstance(value,ast.Call) and isinstance(value.func,ast.Name) and value.func.id=='list'
                    and len(value.args)==1 and 'list' not in args|stores):
                calls.append(value.args[0])
            for call in calls:
                if (isinstance(call,ast.Call) and isinstance(call.func,ast.Attribute) and call.func.attr in ('rows','table')
                        and isinstance(call.func.value,ast.Attribute) and call.func.value.attr=='artifacts'
                        and isinstance(call.func.value.value,ast.Name) and call.func.value.value.id in clients
                        and call.args and isinstance(call.args[0],ast.Name) and call.args[0].id in args-stores):
                    if _feeds_result(fn,stmt):yield call.args[0].id
        if isinstance(stmt,ast.Return):break
        if not isinstance(stmt,ast.With):continue
        for item in stmt.items:
            call=item.context_expr
            if not isinstance(call,ast.Call) or not call.args or not isinstance(call.args[0],ast.Name):continue
            if not isinstance(item.optional_vars,ast.Name):continue
            handle=item.optional_vars.id
            if not _feeds_result(fn,stmt,handle):continue
            port=call.args[0].id
            if (port in args-stores and isinstance(call.func,ast.Attribute) and call.func.attr=='open'
                    and isinstance(call.func.value,ast.Attribute) and call.func.value.attr=='artifacts'
                    and isinstance(call.func.value.value,ast.Name) and call.func.value.value.id in clients
                    and (len(call.args)==1 or isinstance(call.args[1],ast.Constant) and call.args[1].value in ('r','rb','rt'))):
                yield port


def complete_reader(fn,names,*,reference=False):
    """An approved lossless table adapter returns every row in source order."""
    body=fn.body[1:] if ast.get_docstring(fn,clean=False) is not None else fn.body
    if (len(names)!=1 or len(body)!=2 or not isinstance(body[0],ast.ImportFrom)
            or body[0].module!='splime_task' or not isinstance(body[-1],ast.Return)):return False
    expr=body[-1].value
    if (isinstance(expr,ast.Call) and isinstance(expr.func,ast.Attribute) and expr.func.attr=='table'):
        return len(expr.args)==1 and not expr.keywords and set(readers(fn))==set(names)
    if reference:return False
    if isinstance(expr,ast.Dict) and len(expr.values)==1:expr=expr.values[0]
    if not (isinstance(expr,ast.Call) and isinstance(expr.func,ast.Name) and expr.func.id=='list'
            and len(expr.args)==1 and not expr.keywords):return False
    call=expr.args[0]
    return (isinstance(call,ast.Call) and isinstance(call.func,ast.Attribute) and call.func.attr=='rows'
            and len(call.args)==1 and not call.keywords)


def file_ports(op):
    return op.get('file_ports',op.get('port_purposes',{}).get('$files',{}).get('names',()))


def table_output(op):
    return op.get('table_output') or op.get('port_purposes',{}).get('$files',{}).get('table',False)


def allows(op,name,source,previous=None):
    if 'field' in source:return name in file_ports(op)
    if 'step' in source:
        edge=source['step']
        producer=(previous or {}).get(edge['id'],{})
        if producer is None:return False  # not an executable binding
        if table_output(producer):
            return (edge.get('output','result')=='result' and name in file_ports(op)
                    and op.get('port_purposes',{}).get('$files',{}).get('formats',{}).get(name)!='text')
        if edge.get('output','result')=='result':
            from .task_shapes import shape,missing
            if missing(op,name,shape(producer).get('result')):return False
    if name in file_ports(op):return False
    if 'step' in source:
        if op['kind'] in ('agent','text') and name=='task':return False
        schema=op['inputs']['properties'].get(name,{})
        if 'enum' in schema or 'const' in schema:return False
        if schema.get('type')=='string' and 'default' in schema:return False
    return True


def independent(op,row):
    """A legacy library Function with zero input ports cannot consume an attachment.

    Present this as a separate, file-free option only. A typed data stage, a
    required input, a selector with defaults or an unresolved binding is never
    interchangeable with an independent operation.
    """
    return (op.get('kind')=='function' and op.get('available') is True
            and op['inputs'].get('properties')=={} and not op['inputs'].get('required')
            and not row.get('bindings') and not row.get('role') and 'depends' not in row
            and not row.get('parameters') and not row.get('_preserve')
            and bool(row.get('recommendation')))


def reviewing_replacement(plan,row,previous):
    """Review a producer change before re-validating consumers. No execution grant."""
    old=next((s for s in (previous or {}).get('steps',[]) if s['id']==row['id']),None)
    return bool(old and old.get('bindings')==row.get('bindings') and row.get('recommendation')
                and old.get('recommendation')!=row['recommendation']
                and any(b.get('step',{}).get('id')==row['id'] for step in plan['steps']
                        for b in step['bindings'].values()))


def issues(op,row,fields,options=None,previous=None,*,draft=False):
    deps=set(row.get('depends',()))
    found=set()
    complete=op.get('port_purposes',{}).get('$files',{}).get('complete')
    if row.get('_preserve') and row.get('role')=='prepare' and (not complete or row.get('_stream') and not table_output(op)):
        yield dict(kind='completeInput',port=next(iter(file_ports(op)),row['id']))
    linked=False
    for name,b in row['bindings'].items():
        if 'field' in b and b['field'] not in fields:continue
        # A legacy owner can still review a different producer and its schema.
        # This tentative mapping never bypasses the executable graph gate.
        tentative=(row.get('_reselect') and not row.get('role') and 'depends' not in row
                   and 'field' in b and name in op['inputs'].get('required',[])
                   and set(op['inputs']['properties'])=={name} and op['kind']=='function')
        if isinstance(fields,dict) and 'field' in b and not accepts_format(op,name,fields[b['field']]):
            yield dict(kind='sourceRole',port=name)
            continue
        # Only a declared earlier gap is provisional. A concrete selection
        # still goes through the real port, shape and file checks.
        if draft and 'step' in b and previous is not None:
            ref=b['step']['id']
            if ref in previous and previous[ref] is None:
                found.add(ref)
                continue
        if not tentative and not allows(op,name,b,previous):
            yield dict(kind='sourceRole',port=name)
            continue
        if b.get('field') in fields:linked=True
        if 'step' in b:found.add(b['step']['id'])
    for choices in (options or {}).values():
        for b in choices:
            if b.get('field') in fields:linked=True
            if 'step' in b:found.add(b['step']['id'])
    for sid in sorted(deps-found):yield dict(kind='missingSource',port=sid)
    role=row.get('role')
    if role=='report' and row.get('_prior') and not found:
        yield dict(kind='missingSource',port=row['id'])
    elif fields and not linked and not found and (role in DATA_ROLES or row.get('_sole')) and not independent(op,row):
        yield dict(kind='sourceRole',port=next(iter(file_ports(op)),row['id']))


def check_graph(graph,operations):
    ctx=graph.get('task_context',{})
    fields={f['id'] for f in graph['fields'] if f['type']=='file'}
    if not ctx or not fields:return
    from .task_conditions import conflict
    stages=ctx.get('stages',{})
    needs=ctx.get('policy',{}).get('stages',{})
    required=set(ctx.get('requirements',{}).get('columns',{}))
    lineage={}
    rows={r['id']:r for r in graph['steps']}
    for sid,r in rows.items():
        role=stages.get(sid)
        check=dict(r,role=role,_preserve=bool(required or ctx.get('policy',{}).get('fields')) and ctx.get('policy',{}).get('preserve_population'),depends=needs.get(sid,{}).get('inputs',[]),_sole=len(rows)==1,
                   _prior=role=='report' and any(v in DATA_ROLES-{'report'} for v in stages.values()))
        for problem in issues(operations[sid],check,fields,previous=operations):conflict(sid,problem['port'])
    def trace(sid):
        if sid not in lineage:
            ports=rows[sid]['bindings'].values()
            links={v['field'] for v in ports if v.get('field') in fields}
            for v in ports:
                if 'step' in v:links.update(trace(v['step']['id']))
            lineage[sid]=links
        return lineage[sid]
    for sid in rows:
        if stages.get(sid) in DATA_ROLES and not trace(sid):conflict(sid)
    if required and not required<=set().union(*(trace(sid) for sid in rows)):conflict()


def verify_arguments(service,run,step,bound,saved):
    from .process_runtime import _artifact_identity
    from .task_conditions import conflict
    graph=run['snapshot'].get('expanded_graph',run['snapshot'].get('graph',{}))
    if not graph.get('task_context'):return
    for name,b in step['bindings'].items():
        if not ('step' in b or 'field' in b):continue
        actual=saved['function_arguments']
        if name not in actual or name not in bound:conflict(step['id'],name)
        expected=_artifact_identity(bound[name],service.media,('preset',run['id']))
        observed=_artifact_identity(actual[name],service.media,('owner',service.store.owner_id))
        if expected!=observed:conflict(step['id'],name)


def file_kinds(fn,names):
    """Distinguish text-mode file opens from table adapters, including step inputs."""
    found={name:set() for name in names}
    for expr in ast.walk(fn):
        if not (isinstance(expr,ast.Call) and isinstance(expr.func,ast.Attribute)
                and isinstance(expr.func.value,ast.Attribute) and expr.func.value.attr=='artifacts'
                and expr.args and isinstance(expr.args[0],ast.Name) and expr.args[0].id in found):continue
        port=expr.args[0].id
        if expr.func.attr in ('rows','table'):found[port].add('table')
        if expr.func.attr=='open':
            mode=expr.args[1] if len(expr.args)>1 else next((x.value for x in expr.keywords if x.arg=='mode'),None)
            found[port].add('text' if isinstance(mode,ast.Constant) and mode.value in ('r','rt') else 'binary')
    return {name:next(iter(kinds)) for name,kinds in found.items() if len(kinds)==1}


def accepts_format(operation,name,field):
    kind=operation.get('port_purposes',{}).get('$files',{}).get('formats',{}).get(name)
    source=field.get('task_format')
    if kind=='text' and source=='workbook':return False
    if kind=='table' and source=='document':return False
    return True


def input_format(f):
    name=(f.get('name') or '').casefold()
    if name.endswith(('.xlsx','.xlsm')):return 'workbook'
    if f.get('header') or name.endswith(('.csv','.tsv')):return 'table'
    if name.endswith(('.txt','.md','.srt','.vtt','.json','.xml','.pdf','.docx','.jpg','.png','.wav','.mp3')):return 'document'
    return 'unknown'
