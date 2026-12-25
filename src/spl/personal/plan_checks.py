"""Bounded, non-executable diagnostics for planner tool calls."""
import re
from .local_python.service import PythonFailure
from .dialogue import accepts
from .process_graph import checked_assignment
from .task_discovery import project

LIMIT=32
SAFE=re.compile(r'[A-Za-z_][A-Za-z_0-9]{0,63}')


def token(value):
    if not isinstance(value,str) or not SAFE.fullmatch(value) or re.search('secret|token|password|bearer',value,re.I):
        return '?'
    return value


def outline(plan):
    # Keep topology, never literals, fragments of generated code or workbook rows.
    result=[]
    if not isinstance(plan,dict):return result
    rows=plan.get('steps',plan.get('changes'))
    for row in rows[:16] if isinstance(rows,list) else []:
        if not isinstance(row,dict):continue
        args=row.get('bindings')
        inputs={}
        if isinstance(args,dict):
            for name,raw in list(args.items())[:12]:
                if isinstance(raw,dict):inputs[token(name)]=sorted(set(raw)&{'field','step','value'})
        result.append(dict(id=token(row.get('id')),inputs=inputs))
    return result


class Issues:
    def __init__(self,plan):
        self.plan=plan
        self.items=[]
        self.count=0

    def add(self,code,path,expected,allowed=(),example=None,**fields):
        self.count+=1
        if len(self.items)>=LIMIT:return
        self.items.append(dict(code=code,path=path[:200],expected=expected[:180],
                               allowed=list(allowed)[:16],example=example or {'value':'column_name'},**fields))

    def report(self):
        return dict(issues=self.items,remaining=self.count-len(self.items),draft=outline(self.plan))

    def check(self):
        if self.count:
            exc=PythonFailure('task_plan_invalid',422,'The proposal needs correction before approval.')
            exc.details=self.report()
            raise exc


def schema_report(validator,args):
    errors=Issues(args)
    for violation in validator.iter_errors(args):
        path='$'+''.join(f'[{k}]' if isinstance(k,int) else '.'+token(k) for k in violation.absolute_path)
        if violation.validator=='maxProperties' and '.bindings.' in path:
            errors.add('source_conflict',path,'Exactly one source per argument.',('value','field','step'),
                       sources=sorted(set(violation.instance)&{'value','field','step'}))
        else:
            errors.add('schema_'+token(violation.validator),path,'Follow the declared tool schema.',
                       [token(k) for k in (violation.schema or {}).get('required',[])],{'id':'step1'})
    return errors.report()


def verify(plan,files,options,previous,service,dialogue):
    errors=Issues(plan)
    fields={k:{'id':k,'type':'file','value_schema':{'type':'string'}} for k in files}
    earlier={}
    changed=set()
    old={r['id']:r for r in (previous or {}).get('steps',())}
    if (previous or {}).get('title')!=plan['title'] and not accepts(plan['title'],dialogue,'title'):
        errors.add('language','$.title','Write the title in the requested language.')
    for i,parameter in enumerate(plan.get('parameters',[])):
        if not accepts(parameter['label'],dialogue):
            errors.add('language',f'$.parameters[{i}].label','Use the dialogue language for the parameter label.')
    for index,row in enumerate(plan['steps']):
        sid=row['id']
        path=f'$.steps[{index}]'
        if not SAFE.fullmatch(sid) or sid in earlier:
            errors.add('step_id',path+'.id','Use a unique stable step identifier.',example='step1')
        prev=old.get(sid)
        for key in ('goal','expected','purpose','period','units'):
            if key in row and (not prev or prev.get(key)!=row[key]) and not accepts(row[key],dialogue):
                errors.add('language',path+'.'+key,'Write user-facing text in the dialogue language.')
        wanted=row['recommendation']
        echo=prev and wanted==prev.get('recommendation') and prev['bindings'].keys()==row['bindings'].keys()
        if prev and wanted!=prev['recommendation']:changed.add(sid)
        option=None
        operation=None
        if options is not None and wanted:
            matches=[v for k,v in options.items() if wanted in (k,v['name'])]
            if len(matches)!=1:
                if not echo or matches:
                    errors.add('ambiguous_operation' if matches else 'unknown_operation',path+'.recommendation',
                               'Choose one exact search key or leave a gap.',[v['key'] for v in matches],{'recommendation':''})
            else:
                option=matches[0]
                row['recommendation']=option['key']
                if service and 'kind' in option:
                    try:
                        op=service.processes._describe(option)
                        live=project(service,op)
                        if live['available'] and live['key']==option['key']:
                            operation=service.processes._describe({**option,'bindings':row['bindings']}) if op['kind']=='text' else op
                    except PythonFailure as exc:
                        if exc.status not in (403,404,409,422):raise
                    if not operation and not echo:
                        errors.add('unavailable',path+'.recommendation','Search again for an available exact version.')
        args=row['bindings']
        inputs=operation['inputs'].get('properties',{}) if operation else (option or {}).get('inputs',{})
        required=operation['inputs'].get('required',[]) if operation else (option or {}).get('required',[])
        for name in sorted(set(required)-set(args)):
            if operation:
                from .task_ports import purpose
                candidates=[p for p in plan.get('parameters',[]) if p['scope']==sid and not p['consumers']
                            and purpose(p,operation,name)=='contract' and p['type']==inputs[name].get('type')]
                # Only defer a proven one-to-one source until version selection.
                if len(candidates)==1 and sum(purpose(candidates[0],operation,k)=='contract' for k in inputs)==1:
                    continue
            errors.add('missing_input',path+'.bindings.'+token(name),'Bind the declared input.',list(map(token,inputs)))
        if operation and row.get('output') and row['output'] not in operation['outputs']:
            errors.add('unknown_output',path+'.output','Select a declared result port.',list(map(token,operation['outputs'])))
        for name,b in args.items():
            loc=path+'.bindings.'+token(name)
            if not SAFE.fullmatch(name) or option and name not in inputs:
                errors.add('unknown_input',loc,'Use only declared input names.',list(map(token,inputs)))
            if not isinstance(b,dict) or len(b)!=1 or not set(b)<={'field','step','value'}:
                errors.add('source_conflict',loc,'Choose exactly one source.',('field','step','value'))
                continue
            if 'field' in b and b['field'] not in fields:
                errors.add('unknown_file',loc+'.field','Use an attached file ID. Column names are literal values.',
                           list(map(token,files)),{'field':next(iter(files))} if files else None,reference=token(b['field']))
                continue
            if 'step' in b:
                ref=b['step']['id']
                port=b['step'].get('output','result')
                if ref not in earlier:
                    errors.add('step_order',loc+'.step.id','Reference only a previous step.',list(map(token,earlier)))
                    continue
                # A replaced producer invalidates the old consumer selection.
                # Keep it for discussion only. choose() rechecks its actual ports.
                if ref in changed and prev==row:continue
                producer=earlier[ref]
                if not producer:continue  # Named gap. Its real output is checked at selection.
                if not producer['outputs'].get(port):
                    ports=[token(k) for k,v in producer['outputs'].items() if v]
                    errors.add('unknown_port',loc+'.step.output','Use an actual output port.',ports,
                               {'step':{'id':token(ref),'output':ports[0]}} if ports else None)
                    continue
            if operation and name in inputs:
                try:checked_assignment(b,inputs[name],fields,earlier,loc)
                except PythonFailure:
                    errors.add('wrong_type',loc,'Expected '+str(inputs[name].get('type','compatible type')),('field','value','step'))
                if operation['kind'] in ('agent','text') and name=='task' and 'field' in b:
                    errors.add('file_prompt',loc,'A file is not a text instruction. Read it in a separate step.')
        if operation:
            from .task_lineage import issues as lineage,reviewing_replacement
            review=reviewing_replacement(plan,row,previous)
            for item in lineage(operation,dict(row,_reselect=review,_sole=len(plan['steps'])==1,_prior=bool(earlier)),fields,previous=earlier,draft=True):
                errors.add('unverified_source',path+'.bindings.'+token(item['port']),
                    'Use a verified file reader or bind the required previous output. A string, a dataset selector or a literal cannot stand in for data. Leave an implementation gap.',
                    [*operation.get('file_ports',()),*earlier],{'recommendation':''})
            if row.get('role')=='evaluate' and not any(
                    r.get('role')=='train' and any(b.get('step',{}).get('id')==r['id'] for b in args.values())
                    for r in plan['steps'][:index]):
                errors.add('missing_training',path+'.bindings','Bind the trained model output or leave this step unassigned.')
        earlier[sid]=operation
    errors.check()


def diagnostic(exc,plan):
    if exc.code=='task_plan_invalid' and getattr(exc,'details',None):return exc.details
    errors=Issues(plan)
    errors.add('invalid_edit','$','Use the supplied step IDs and declared bindings. No private references.')
    return errors.report()


def feedback(report,context):
    return dict(is_error=True,content='Repair only these defects. Retain every requested result, previous answer and correction. '
                'Use the supplied file IDs, literal column names and verified earlier ports. Return one corrected tool call.',
                files=context.get('task_files',[]),**report)


def reject(agents,run,report):
    from .agents import StopAgent
    from .task_protocol import remember
    remember(agents,run,report)
    # Keep call IDs for protocol pairing. Only the safe outline travels back.
    messages=run['messages']
    if messages[-1]['role']=='assistant':
        last=messages[-1]
        last.pop('reasoning_content',None)
        last['content']=''
        for call in last.get('tool_calls',[]):
            if call['function']['name']!='find_operations':
                call['function']['arguments']='{}'
    agents._update(run['id'],repairs=run['repairs']+1,messages=messages)
    return feedback(report,run.get('chat_context',{}))
