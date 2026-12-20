"""Bounded, value-free descriptions of statically known Function interfaces."""
import ast
import re


def _key(node):
    if isinstance(node,ast.Constant) and isinstance(node.value,str) and re.fullmatch(r'[\w .-]{1,64}',node.value):
        return node.value


def _output(expr,depth=0):
    if depth>4:return None
    if isinstance(expr,ast.Dict) and len(expr.keys)<=32 and all(_key(k) for k in expr.keys):
        return {_key(k):_output(v,depth+1) for k,v in zip(expr.keys,expr.values)}
    if isinstance(expr,ast.Constant):
        return type(expr.value).__name__
    if isinstance(expr,ast.ListComp):return [_output(expr.elt,depth+1)]
    if isinstance(expr,ast.List) and len(expr.elts)==1:return [_output(expr.elts[0],depth+1)]
    return None


def _path(node):
    path=[]
    while isinstance(node,ast.Subscript) and isinstance(node.ctx,ast.Load) and len(path)<6:
        key=_key(node.slice)
        if key is None:
            if not isinstance(node.slice,ast.Constant) or node.slice.value!=0:return None
            key=0
        path.insert(0,key)
        node=node.value
    if isinstance(node,ast.Name) and path:return node.id,path


def _alternatives(stmt,args):
    # Branches guarded by literal membership followed by an explicit refusal.
    # An optional get() or a fallback that works without the keys is fine.
    port=None
    names=[]
    while isinstance(stmt,ast.If):
        test=stmt.test
        if not (isinstance(test,ast.Compare) and len(test.ops)==1 and isinstance(test.ops[0],ast.In)
                and _key(test.left) and isinstance(test.comparators[0],ast.Name)):return
        name=test.comparators[0].id
        if name not in args or port not in (None,name):return
        port=name
        names.append(_key(test.left))
        if len(stmt.orelse)!=1:return
        stmt=stmt.orelse[0]
    if isinstance(stmt,ast.Raise) and len(names)<=16:return port,names


def contract(fn):
    """Only exact literal returns and unconditional argument reads. Keep dynamic shapes unknown."""
    result={}
    returns=[_output(n.value) for n in ast.walk(fn) if isinstance(n,ast.Return)]
    if returns and returns[0] is not None and all(v==returns[0] for v in returns):
        result['result']=returns[0]
    args={a.arg for a in fn.args.args}
    reads={}
    for stmt in fn.body:
        if alternatives:=_alternatives(stmt,args):
            result['one_of']={alternatives[0]:alternatives[1]}
        if not isinstance(stmt,(ast.Return,ast.Assign,ast.AnnAssign,ast.Import,ast.ImportFrom,ast.Expr)):break
        if isinstance(stmt,(ast.Import,ast.ImportFrom)):continue
        node=stmt.value
        if node is None:continue
        # Respect optional reads, short circuiting and Python control flow.
        if not any(isinstance(n,(ast.BoolOp,ast.IfExp,ast.Lambda,ast.comprehension)) for n in ast.walk(node)):
            for child in ast.walk(node):
                pair=_path(child)
                if not pair or pair[0] not in args:continue
                paths=reads.setdefault(pair[0],[])
                if pair[1] not in paths and len(paths)<16:paths.append(pair[1])
        args-={n.id for n in ast.walk(stmt) if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Store)}
        if isinstance(stmt,ast.Return):break
    if reads:result['required']=reads
    return result


def shape(op):
    return op.get('contract',op.get('port_purposes',{}).get('$contract',{}))


def missing(op,name,value,*,runtime=False):
    options=shape(op).get('one_of',{}).get(name)
    if options and (value is not None or runtime) and (not isinstance(value,dict) or not set(value).intersection(options)):
        return ' / '.join(options)
    for path in shape(op).get('required',{}).get(name,()):
        here=value
        for key in path:
            if here is None and not runtime:break
            if isinstance(key,int):
                if isinstance(here,list) and here:
                    here=here[0]
                    continue
            elif isinstance(here,dict) and key in here:
                here=here[key]
                continue
            return '.'.join(map(str,path))


def check_values(step,op,run):
    from .process_runtime import value_for
    from .local_python.service import PythonFailure
    for name,binding in step.get('bindings',{}).items():
        if 'step' not in binding or not any(name in shape(op).get(k,{}) for k in ('required','one_of')):continue
        path=missing(op,name,value_for(binding,run),runtime=True)
        if path:
            ctx=run['snapshot']['graph'].get('task_context',{})
            ru=ctx.get('dialogue',{}).get('response_language')=='ru'
            link=f"{binding['step']['id']} → {step['id']}.{name}"
            detail=f'Отсутствует поле {path}. Проверьте связь {link}.' if ru else f'Missing field {path}. Check the link {link}.'
            raise PythonFailure('task_result_shape',422,detail)
