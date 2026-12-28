"""Bounded, versioned views over real process outputs; never an executor.

Extensions are declared by schema ``x-splime-view`` or an exact Function result
envelope ``{$splime_view: {version: 1, type: ...}, data: ...}``. Unsupported
declarations remain ordinary JSON/downloads. No renderer can supply a URL,
script, computed metric or permission; artifacts must resolve in the run scope.
"""
from itertools import islice
import json
import math
from urllib.parse import quote

from .database import decode
from .local_python.service import PythonFailure
from .process_graph import affected
from .process_runtime import SUCCESS
from .source_preview import file_preview,checked_options
from .studio_presets import valid_value

VERSION=1
TYPES={'text','markdown','json','file','files','image','audio','table','metrics','chart'}
PREVIEW_BYTES=24<<10
MAX_ROWS=50
MAX_COLUMNS=24
MAX_POINTS=200
MAX_ARTIFACTS=24


def fail(code,message,status=422):raise PythonFailure(code,status,message)


class Preview:
    def __init__(self,budget=PREVIEW_BYTES):self.remaining=budget;self.truncated=False;self.visited=0
    def text(self,value,limit=2048):
        text=str(value);raw=text[:limit].encode('utf-8');maximum=max(0,min(len(raw),self.remaining))
        result=raw[:maximum].decode('utf-8',errors='ignore');self.remaining-=maximum
        self.truncated|=len(result)!=len(text)
        return result
    def value(self,value,depth=0):
        self.visited+=1
        if self.remaining<=0 or depth>6 or self.visited>1024:self.truncated=True;return '…'
        self.remaining-=8
        if value is None or type(value) in {bool,int}:return value
        if type(value) is float:return value if math.isfinite(value) else None
        if isinstance(value,str):return self.text(value)
        if isinstance(value,list):
            result=[]
            for item in islice(value,MAX_ROWS):
                if self.remaining<=0:self.truncated=True;break
                result.append(self.value(item,depth+1))
            self.truncated|=len(result)<len(value);return result
        if isinstance(value,dict):
            result={}
            for key,item in islice(value.items(),MAX_COLUMNS):
                if self.remaining<=0:self.truncated=True;break
                # Reserve the exact key before visiting its child. Assignment
                # evaluates the RHS first; a large child must not exhaust the
                # budget and rename its parent or merge truncated key prefixes.
                if not isinstance(key,str) or len(key)>120 or len(key.encode('utf-8'))>self.remaining:
                    self.truncated=True;continue
                self.remaining-=len(key.encode('utf-8'))
                result[key]=self.value(item,depth+1)
            self.truncated|=len(result)<len(value);return result
        self.truncated=True;return '[Unsupported value]'


def declaration(value,schema):
    metadata=schema.get('x-splime-view') if isinstance(schema,dict) else None
    data=value
    if isinstance(value,dict) and set(value)=={'$splime_view','data'}:
        metadata=value['$splime_view'];data=value['data']
    if metadata is None:return None,data,None
    allowed={'version','type','title','unit','x_label','y_label','x_unit','y_unit','options'}
    if (not isinstance(metadata,dict) or set(metadata)-allowed or type(metadata.get('version')) is not int
        or metadata['version']!=1 or not isinstance(metadata.get('type'),str) or metadata['type'] not in TYPES
        or any(not isinstance(metadata[k],str) or len(metadata[k])>200 for k in ('title','unit','x_label','y_label','x_unit','y_unit') if k in metadata)):
        return None,value,'Unsupported presentation declaration. The original result is preserved.'
    if 'options' in metadata:
        try:checked_options(metadata['options'])
        except PythonFailure:return None,value,'Unsupported file preview options. Download the original result.'
    return metadata,data,None


def selected_value(binding,run):
    # Read-only projection of the same confirmed values used by value_for.
    # Avoid deepcopy of large inline tables merely to produce a small preview.
    if 'value' in binding:return binding['value']
    if 'field' in binding:return run['snapshot']['inputs'][binding['field']]
    source=next(s for s in run['steps'] if s['id']==binding['step']['id'])
    if source['state'] not in SUCCESS or not source.get('end_confirmed'):raise KeyError(source['id'])
    output=binding['step'].get('output','result');result=source['result']
    if output=='result':return result
    if output=='json_text':return json.dumps(result,ensure_ascii=False,allow_nan=False)
    if output=='text':
        from .studio_presets import StudioPresets
        return StudioPresets.result_text(result)
    if output=='first_image':result=result['images'][0]
    else:result=result[output]
    if output in {'image','audio','mask','first_image'} and isinstance(result,dict):return result.get('media',result)
    if output=='images' and isinstance(result,list):return [v.get('media',v) if isinstance(v,dict) else v for v in result]
    return result


def refs(value):
    pending=[value];seen=set();visited=0
    while pending and visited<2048 and len(seen)<MAX_ARTIFACTS:
        item=pending.pop();visited+=1
        if isinstance(item,str) and item.startswith('media:') and item not in seen:seen.add(item);yield item
        elif isinstance(item,dict):pending.extend(reversed(list(islice(item.values(),128))))
        elif isinstance(item,list):pending.extend(reversed(list(islice(item,128))))


def artifact(service,ref,scope,names=None):
    # Verify the producing run grant first, then reuse an existing exact owner
    # grant. Reopening a result must not create another ref on every poll.
    metadata=service.media.metadata(ref,scope)
    owner_scope=('owner',service.store.owner_id)
    with service.media.lock,service.store.transaction() as c:
        obj=service.media._resolve(c,ref,scope)
        filename=service.media._filename(c,ref,scope)
        # Equal bytes can have different filenames. The HTTP download uses
        # the owner grant, including when Results opens before the run ends.
        owners=c.execute("SELECT ref FROM media_refs WHERE sha256=? AND scope_kind=? AND scope_id=? ORDER BY rowid",
                         (obj['sha256'],*owner_scope))
        owner_ref=next((row[0] for row in owners if service.media._filename(c,row[0],owner_scope)==filename),None)
        if not owner_ref:
            owner_ref=service.media._granted_ref(c,obj,ref,scope,owner_scope,preserve_filename=True)
    if names and obj['sha256'] in names:metadata['filename']=names[obj['sha256']]
    with service.media.opened(owner_ref,owner_scope):pass
    return {**metadata,'media_ref':owner_ref,'download_url':'/personal/v1/media/'+quote(owner_ref,safe=''),'availability':'ready'}


def artifact_names(service,child_id):
    # Function publication already records exact filenames in its own Task.
    # Read only that accepted child metadata, never guess a name from another
    # upload with the same bytes or reread its complete input/result payload.
    with service.store.transaction() as c:
        rows=c.execute("SELECT a.value FROM python_tasks AS p,json_each(p.body,'$.artifact_outputs') AS a WHERE p.id=? LIMIT ?",(child_id,MAX_ARTIFACTS)).fetchall()
    result={}
    for row in rows:
        item=decode(row[0]);ref=item.get('media_ref','')
        if ref.startswith('media:') and isinstance(item.get('filename'),str):result[ref.split('.',1)[0][6:]]=item['filename']
    return result


def table(data,preview):
    if isinstance(data,list):
        sample=data[:MAX_ROWS]
        if not all(isinstance(row,dict) for row in sample):raise ValueError('Table rows must be objects.')
        columns=list(dict.fromkeys(key for row in sample for key in islice(row,MAX_COLUMNS)))[:MAX_COLUMNS]
        rows=[[preview.value(row.get(key)) for key in columns] for row in sample]
        preview.truncated|=len(data)>MAX_ROWS or any(len(row)>MAX_COLUMNS for row in sample)
        return {'columns':[{'name':preview.text(key,120)} for key in columns],'rows':rows,'total_rows':len(data)}
    if not isinstance(data,dict) or not isinstance(data.get('columns'),list) or not isinstance(data.get('rows'),list):raise ValueError('Use table columns and row arrays, or an array of row objects.')
    columns=[]
    for value in data['columns'][:MAX_COLUMNS]:
        if isinstance(value,str):columns.append({'name':preview.text(value,120)})
        elif isinstance(value,dict) and isinstance(value.get('name',value.get('label')),str):columns.append({'name':preview.text(value.get('name',value.get('label')),120),'unit':preview.text(value.get('unit',''),80)})
        else:raise ValueError('Declare table column names.')
    rows=[]
    for row in data['rows'][:MAX_ROWS]:
        if not isinstance(row,list) or len(row)!=len(data['columns']):raise ValueError('Every table row must match its columns.')
        if preview.remaining<=0:preview.truncated=True;break
        rows.append([preview.value(v) for v in row[:len(columns)]])
    preview.truncated|=len(rows)<len(data['rows']) or len(columns)<len(data['columns'])
    return {'columns':columns,'rows':rows,'total_rows':len(data['rows'])}


def metrics(data,preview):
    values=[{'label':key,'value':value} for key,value in islice(data.items(),MAX_COLUMNS)] if isinstance(data,dict) else data
    if not isinstance(values,list):raise ValueError('Metrics must contain declared labels and numeric values.')
    result=[]
    for item in values[:MAX_COLUMNS]:
        if not isinstance(item,dict) or not isinstance(item.get('label'),str) or type(item.get('value')) not in {int,float} or not math.isfinite(item['value']):raise ValueError('Metrics accept finite numeric values, not numbers parsed from text.')
        result.append({'label':preview.text(item['label'],120),'value':item['value'],'unit':preview.text(item.get('unit',''),80)})
    preview.truncated|=len(values)>MAX_COLUMNS or isinstance(data,dict) and len(data)>MAX_COLUMNS
    return {'metrics':result}


def chart(data,preview):
    if not isinstance(data,dict) or data.get('kind','line') not in {'line','bar','scatter'} or not isinstance(data.get('x'),list) or not isinstance(data.get('series'),list):raise ValueError('Declare chart kind, x values and named numeric series.')
    count=min(MAX_POINTS,len(data['x']),max(1,preview.remaining//(128+24*min(8,len(data['series'])))));xs=data['x'][:count]
    if any(not isinstance(x,str) and (type(x) not in {int,float} or not math.isfinite(x)) for x in xs):raise ValueError('Chart coordinates must be finite numbers or explicit labels.')
    result=[]
    for item in data['series'][:8]:
        if not isinstance(item,dict) or not isinstance(item.get('name'),str) or not isinstance(item.get('values'),list) or len(item['values'])!=len(data['x']):raise ValueError('Each named chart series must match the x coordinates.')
        values=item['values'][:count]
        if any(v is not None and (type(v) not in {int,float} or not math.isfinite(v)) for v in values):raise ValueError('Chart values must be finite numeric data, not free model text.')
        result.append({'name':preview.text(item['name'],120),'values':values})
    preview.remaining-=count*(24+24*len(result));preview.truncated|=count<len(data['x']) or len(data['series'])>8
    return {'kind':data.get('kind','line'),'x':[preview.text(x,120) if isinstance(x,str) else x for x in xs],'series':result,
            'total_points':len(data['x']),**{k:preview.text(data.get(k,''),120) for k in ('x_label','y_label','x_unit','y_unit')}}


def provenance(run,output):
    sid=output['binding'].get('step',{}).get('id');saved=next((s for s in run['steps'] if s['id']==sid),{})
    spec=run['snapshot'].get('process_steps',{}).get(sid,{})
    identity=spec.get('identity',{});observed=saved.get('provenance',{})
    return {'run_id':run['id'],'process_id':run['snapshot']['process_id'],'process_version':run['snapshot']['process_version'],
            'step_id':sid,'child_id':saved.get('child_id'),'operation':{k:spec.get('operation',{}).get(k) for k in ('kind','name','entity','version','profile','task')},
            'identity':{k:identity[k] for k in ('id','version','source_digest','execution_digest','model_revision','revision') if k in identity},
            'model':{k:observed[k] for k in ('profile_id','profile_title','profile_revision','model_profile','model_revision','placement','accelerator') if k in observed},
            'source_revisions':[{'source_id':v['id'],'revision':v['revision'],'identity_digest':v.get('identity_digest')} for v in run['snapshot'].get('source_provenance',[])[:24]],
            'reused_from':saved.get('reused_from'),'finished_at':saved.get('finished_at')}


def present(processes,run_id,offset=0,limit=12):
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=12:fail('invalid_schema','Choose a nonnegative result offset and a page size from 1 to 12.')
    run=processes.run(run_id);service=processes.service;snapshot=run['snapshot'];outputs=snapshot['public_outputs']
    current=processes.get(snapshot['process_id']);changed=affected(snapshot['graph'],current['graph'])
    result={'version':VERSION,'run_id':run_id,'process_id':snapshot['process_id'],'process_version':snapshot['process_version'],'state':run['state'],'end_confirmed':run['end_confirmed'],'entries':[],
            'total':len(outputs),'offset':offset,'has_more':offset+limit<len(outputs),'preview_limits':{'bytes_per_output':PREVIEW_BYTES,'rows':MAX_ROWS,'columns':MAX_COLUMNS,'chart_points':MAX_POINTS,'artifacts':MAX_ARTIFACTS}}
    names_cache={}
    for name,output in islice(outputs.items(),offset,offset+limit):
        preview=Preview();sid=output['binding'].get('step',{}).get('id')
        entry={'id':name,'name':name,'version':VERSION,'type':'json','availability':'ready','preview':{},'artifacts':[],'truncated':False,
               'original_url':'/personal/v1/process-runs/'+quote(run_id,safe='')+'/outputs/'+quote(name,safe=''),
               'stale':any(sid==v or sid and sid.startswith(v+'__') for v in changed),'provenance':provenance(run,output)}
        result['entries'].append(entry)
        producer=entry['provenance']['operation'].get('kind')
        entry['data_origin']='function_result' if producer=='function' else 'model_result' if producer in {'text','native','agent'} else 'input'
        try:value=selected_value(output['binding'],run)
        except (KeyError,StopIteration):entry.update(availability='unavailable',message='The producer has no confirmed successful result.');continue
        if sid and type(value) in (int,float):
            context=snapshot['graph'].get('task_context',{})
            guard=context.get('policy',{}).get('outputs',{}).get(sid,{})
            step=next((s for s in run['steps'] if s['id']==sid),{})
            checked=step.get('verified_output')
            if (checked and step.get('result')==value and step.get('end_confirmed') and
                    guard.get('method')==checked.get('method') and guard.get('fields')==[checked.get('field')]):
                entry['name']=guard.get('goal') or name
                entry['measurement']={'count':checked['count'],'language':context.get('dialogue',{}).get('response_language','en')}
        metadata,data,issue=declaration(value,output.get('schema',{}))
        if issue:entry['message']=issue
        entry['schema']=Preview(2048).value(output.get('schema',{}))
        if metadata:entry['presentation']={k:v for k,v in metadata.items() if k!='options'}
        if not valid_value(output.get('schema',{}),value):
            entry.update(availability='schema_mismatch',message='The actual result does not match its declared schema. Its original data is preserved.');data=value;metadata=None
        try:
            names={};child=entry['provenance'].get('child_id')
            if child and entry['provenance']['operation'].get('kind')=='function':
                if child not in names_cache:names_cache[child]=artifact_names(service,child)
                names=names_cache[child]
            for ref in refs(value):entry['artifacts'].append(artifact(service,ref,('preset',run_id),names))
        except (PythonFailure,OSError) as exc:
            entry['message']=exc.public_message if isinstance(exc,PythonFailure) else 'The original file is unavailable. Its saved result reference is preserved.'
            entry['availability']='artifact_unavailable'
        chosen=metadata['type'] if metadata else 'file' if isinstance(data,str) and data.startswith('media:') else 'files' if isinstance(data,list) and data and all(isinstance(v,str) and v.startswith('media:') for v in data) else 'text' if isinstance(data,str) else 'table' if isinstance(data,list) and data and all(isinstance(v,dict) for v in data[:MAX_ROWS]) else 'json'
        try:
            if chosen in {'file','image','audio','files'}:
                if not entry['artifacts']:raise ValueError('The file presentation has no authorized artifact.')
                first=entry['artifacts'][0]
                if chosen=='files':entry['preview']={'files':entry['artifacts']};preview.truncated|=isinstance(data,list) and len(data)>MAX_ARTIFACTS
                else:
                    with service.media.opened(first['media_ref'],('owner',service.store.owner_id)) as (stream,_):file=file_preview(stream,first,checked_options((metadata or {}).get('options')))
                    chosen=file['kind'] if chosen=='file' else chosen
                    if chosen=='text' and first['media_type']=='text/markdown':chosen='markdown'
                    if chosen=='image':
                        safe=first['media_type'] in {'image/png','image/jpeg','image/webp','image/gif'} and first['bytes']<=8<<20 and bool(first.get('width')) and bool(first.get('height')) and first['width']*first['height']<=20_000_000
                        entry['preview']={'media_ref':first['media_ref'],'inline':safe,'alt':(metadata or {}).get('title',name)}
                        if not safe:entry['message']='Image preview exceeds the bounded viewer or its format is unsupported. Download the original.'
                    elif chosen=='audio':entry['preview']={'media_ref':first['media_ref'],'inline':first['media_type'].startswith('audio/'),'preload':'none'}
                    elif chosen=='table':
                        entry['preview']=table(file,preview);entry['preview']['issues']=preview.value(file.get('issues',[]));preview.truncated|=file.get('truncated',False)
                    else:entry['preview']=preview.value(file);preview.truncated|=file.get('truncated',False)
            elif chosen in {'text','markdown'}:
                if not isinstance(data,str):raise ValueError('Text presentation requires an actual string result.')
                entry['preview']={'text':preview.text(data,PREVIEW_BYTES)}
            elif chosen=='table':entry['preview']=table(data,preview)
            elif chosen=='metrics':entry['preview']=metrics(data,preview)
            elif chosen=='chart':entry['preview']=chart(data,preview)
            else:entry['preview']={'value':preview.value(data)}
        except (ValueError,PythonFailure,OSError) as exc:
            chosen='json';entry['preview']={'value':preview.value(value)}
            if entry['availability']!='artifact_unavailable':entry['message']=exc.public_message if isinstance(exc,PythonFailure) else str(exc)
            if isinstance(exc,OSError):entry.update(availability='artifact_unavailable',message='The original file became unavailable. Its saved result reference is preserved.')
        entry.update(type=chosen,truncated=preview.truncated)
    return result


def original(processes,run_id,name):
    run=processes.run(run_id);output=run['snapshot']['public_outputs'].get(name)
    if output is None:fail('process_output_missing','This exact run has no such public output.',404)
    try:value=selected_value(output['binding'],run)
    except (KeyError,StopIteration):fail('process_output_unavailable','The producer has no confirmed successful result.',409)
    # Original data may contain scoped artifact handles. Only grant references
    # actually present in this output; the view does not create file authority.
    return processes.service.media.bind(value,('preset',run_id),('owner',processes.store.owner_id))


def workspace(processes,run_id):
    """Read-only run facts for UI polling, without repeatedly shipping tables.

    Graph identity/step links are exact. Only literal values and diagnostic
    payloads are previewed; this projection is never accepted as an editable
    graph or execution snapshot. The ordinary SDK run/results API is unchanged.
    """
    run=processes.run(run_id);snapshot=run['snapshot']
    fields=('id','name','source','created_at','state','end_confirmed','duration_seconds','cancel_requested','recovery_required','usage','effective_budgets','attempt_started_at','finished_at','queue_reason')
    value={key:run[key] for key in fields if key in run};value['workspace_projection']=True
    changed=affected(snapshot['graph'],processes.get(snapshot['process_id'])['graph'])
    value['stale_steps']=[step['id'] for step in run['steps'] if any(step['id']==sid or step['id'].startswith(sid+'__') for sid in changed)]
    errors=Preview(2048);value['error']=errors.value(run.get('error'));value['error_truncated']=errors.truncated
    value['steps']=[]
    for step in run['steps']:
        item={key:step[key] for key in ('id','kind','name','state','child_id','chat_id','end_confirmed','started_at','finished_at','queue_reason','dispatch_intent','reused_from') if key in step}
        if step.get('mcp_review') and step['state']=='awaiting_approval':
            # Approval must show the complete bounded payload, never a preview.
            item['mcp_review']=step['mcp_review']
        if step.get('instruction_receipt'):
            info=step['instruction_receipt']
            item['instruction_receipt']={k:info[k] for k in ('accepted_length','additions','bindings','language_added') if k in info}
            for k in ('template','accepted_system'):
                if k in info and len(info[k])<=4096:item['instruction_receipt'][k]=info[k]
        for key in ('actual_input','result','error','provenance'):
            if key in step:
                preview=Preview(2048);item[key]=preview.value(step[key]);item[key+'_truncated']=preview.truncated
        value['steps'].append(item)
    def graph_view(graph):
        if not isinstance(graph,dict):return None
        steps=[]
        for step in graph.get('steps',[]):
            item={k:step[k] for k in ('id','kind','entity','version','profile','task','reuse') if k in step};item['bindings']={}
            operation=snapshot.get('process_steps',{}).get(step['id'],{}).get('operation',{})
            if operation.get('name'):item['name']=operation['name']
            for port,binding in step.get('bindings',{}).items():
                if 'value' in binding:
                    preview=Preview(512);item['bindings'][port]={'value':preview.value(binding['value'])}
                    if preview.truncated:item['bindings'][port]['preview_truncated']=True
                else:item['bindings'][port]=binding
            if 'when' in step:item['when']=step['when']
            steps.append(item)
        fields=[]
        for field in graph.get('fields',[]):
            preview=Preview(1024);fields.append(preview.value({k:v for k,v in field.items() if k!='default'}))
        outputs={}
        for name,output in graph.get('outputs',{}).items():
            preview=Preview(2048);outputs[name]={'binding':output['binding'],'schema':preview.value(output.get('schema',{})),'schema_truncated':preview.truncated}
        return {'schema_version':graph.get('schema_version',1),'steps':steps,'fields':fields,'outputs':outputs,'budgets':graph.get('budgets',{}),'preview_only':True}
    accepted={key:snapshot[key] for key in ('process_graph_version','process_id','process_version','execution_mode','parallelism','replay_policy','view_manifest_version') if key in snapshot}
    accepted['graph']=graph_view(snapshot.get('graph'));accepted['expanded_graph']=graph_view(snapshot.get('expanded_graph'))
    accepted['config']={'kind':'workflow','steps':accepted['expanded_graph']['steps'],'fields':accepted['expanded_graph']['fields'],'budgets':snapshot['config']['budgets']}
    accepted['models']=[{k:pin[k] for k in ('profile','revision','task','placement','title','license') if k in pin} for pin in snapshot.get('models',[])]
    accepted['process_steps']={sid:{'dependencies':spec.get('dependencies',[]),'provenance':spec.get('provenance'),
        'operation':{k:spec.get('operation',{}).get(k) for k in ('kind','name','entity','version','profile','task')}} for sid,spec in snapshot.get('process_steps',{}).items()}
    inputs=Preview(2048);accepted['inputs']=inputs.value(snapshot.get('inputs',{}));accepted['inputs_truncated']=inputs.truncated
    accepted['source_provenance']=[{k:source[k] for k in ('id','revision','name','identity_digest','kind') if k in source} for source in snapshot.get('source_provenance',[])]
    value['snapshot']=accepted
    return value
