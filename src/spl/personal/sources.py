"""Immutable input versions over existing experience metadata and scoped media."""
from copy import deepcopy
import json
import time

from jsonschema import Draft202012Validator, SchemaError
from referencing.exceptions import Unresolvable

from .database import decode,encode
from .local_python.service import PythonFailure,operation_id
from .validation import new_id,digest,validate
from .source_preview import checked_options,file_preview

INLINE_BYTES=256<<10
KINDS={'value','text','json','file','files'}


def fail(code,message,status=422):raise PythonFailure(code,status,message)


def _json(value):
    try:raw=json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8')
    except (TypeError,ValueError,OverflowError,RecursionError):fail('source_value_invalid','Use a finite JSON-compatible value.')
    if len(raw)>INLINE_BYTES:fail('source_value_too_large','Inline values support 256 KiB. Upload larger data as a source file.')
    return raw


def _local_schema(value,depth=0):
    if depth>64:fail('source_schema_invalid','The source schema exceeds the supported nesting depth.')
    if isinstance(value,dict):
        for key,child in value.items():
            if key in {'$ref','$dynamicRef'} and (not isinstance(child,str) or not child.startswith('#')):fail('source_schema_invalid','Source schemas may reference local definitions only. No external schema was read.')
            _local_schema(child,depth+1)
    elif isinstance(value,list):
        for child in value:_local_schema(child,depth+1)


class SourceService:
    def __init__(self,service):self.service=service;self.store=service.store;self.media=service.media
    @property
    def owner_scope(self):return ('owner',self.store.owner_id)
    def _read(self,conn,key):
        row=conn.execute('SELECT body FROM experience WHERE id=?',(key,)).fetchone()
        return decode(row[0]) if row else None
    def _write(self,conn,key,value):
        conn.execute('INSERT INTO experience VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body',(key,encode(value)))
    def _metadata(self,value):
        result={k:deepcopy(v) for k,v in value.items() if k not in {'value'}}
        if 'value' in value:result['inline_bytes']=len(_json(value['value']))
        return result
    def _availability(self,value):
        result=deepcopy(value);files=result.get('items',[]) if result['kind']=='files' else [result['artifact']] if result['kind']=='file' else []
        missing=[]
        for item in files:
            try:
                with self.media.opened(item['media_ref'],self.owner_scope):pass
                item['state']='ready'
            except PythonFailure as exc:
                if exc.code not in {'media_missing','media_scope_denied'}:raise
                item['state']='missing';missing.append(item['media_ref'])
            except OSError:
                item['state']='missing';missing.append(item['media_ref'])
        # Older versions lost upload names when pinning an already pinned ref.
        # Recover a display hint only from this exact source's own history. The
        # stored version, identity and reference authorities remain untouched.
        unnamed=[item for item in files if item.get('filename') in {None,'','Source file','Source media'}]
        if unnamed:
            with self.store.transaction() as conn:
                unnamed=[item for item in unnamed if self.media._filename(conn,item['media_ref'],self.owner_scope) is None]
                if unnamed:
                    rows=conn.execute("SELECT body FROM experience WHERE id LIKE ? AND CAST(substr(id,length(?)+1) AS INTEGER)<? ORDER BY CAST(substr(id,length(?)+1) AS INTEGER) DESC LIMIT 100",('source/'+value['id']+'/%','source/'+value['id']+'/',value['revision'],'source/'+value['id']+'/')).fetchall()
                    for row in rows:
                        prior=decode(row[0])
                        if prior.get('id')!=value['id'] or prior.get('project_id')!=self.store.project_id or prior.get('owner_id')!=self.store.owner_id:continue
                        candidates=prior.get('items',[]) if prior.get('kind')=='files' else [prior['artifact']] if prior.get('kind')=='file' else []
                        for item in unnamed:
                            if 'display_filename' in item:continue
                            match=next((old for old in candidates if old.get('sha256')==item.get('sha256') and old.get('bytes')==item.get('bytes') and isinstance(old.get('filename'),str) and old['filename'] not in {'','Source file','Source media'}),None)
                            if match:item['display_filename']=match['filename']
        result['availability']={'state':'missing' if missing else 'ready','missing_files':len(missing),'automatic_replay':False}
        return result
    def _presentation(self,conn,value):
        state=self._read(conn,'source-presentation/'+value['id'])
        return {**value,**({'archived':state['archived'],'presentation_revision':state['revision']} if state else {})}
    def list(self,q='',offset=0,limit=24,archived=False):
        if not isinstance(q,str) or len(q)>1024 or type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100 or type(archived) is not bool:fail('source_query_invalid','Use a nonnegative offset, a page size from 1 to 100 and an archived view.')
        with self.store.transaction() as conn:
            where="id LIKE 'source/%' AND length(id)-length(replace(id,'/',''))=1 AND json_extract(body,'$.project_id')=? AND json_extract(body,'$.owner_id')=? AND instr(coalesce(json_extract(body,'$.name_search'),lower(json_extract(body,'$.name'))),?)>0"
            where+=" AND coalesce((SELECT json_extract(p.body,'$.archived') FROM experience p WHERE p.id='source-presentation/'||json_extract(experience.body,'$.id')),0)=?"
            params=(self.store.project_id,self.store.owner_id,q.casefold(),int(archived))
            total=conn.execute('SELECT count(*) FROM experience WHERE '+where,params).fetchone()[0]
            rows=[self._presentation(conn,decode(r[0])) for r in conn.execute('SELECT body FROM experience WHERE '+where+' ORDER BY id LIMIT ? OFFSET ?',(*params,limit,offset))]
        return dict(schema_version=1,sources=[self._metadata(self._availability(v)) for v in rows],total=total,offset=offset,limit=limit,has_more=offset+limit<total)
    def get(self,entity,revision=None):
        if isinstance(entity,dict):
            if set(entity)!={'source_id','revision'}:fail('source_reference_invalid','Select an exact source and revision.')
            entity,revision=entity['source_id'],entity['revision']
        validate('personal_id',entity)
        if revision is not None and (type(revision) is not int or revision<1):fail('source_reference_invalid','Select a positive source revision.')
        key='source/'+entity+('/'+str(revision) if revision is not None else '')
        with self.store.transaction() as conn:
            value=self._read(conn,key)
            if value is not None and revision is None:value=self._presentation(conn,value)
        if value is None:fail('source_missing','This saved source version is unavailable.',404)
        if value.get('project_id')!=self.store.project_id or value.get('owner_id')!=self.store.owner_id:fail('source_scope_denied','This source belongs to another scope.',403)
        return self._availability(value)
    def receipt(self,operation):
        operation_id(operation)
        with self.store.transaction() as conn:value=self._read(conn,'source-command/'+operation)
        if value is None:fail('source_command_missing','This source command has not been accepted.',404)
        return deepcopy(value['result'])
    def presentation(self,entity,body):
        """Hide a source from new selections without deleting any historical input."""
        python=getattr(self.service,'local_python',None)
        if python is not None:python._mutation()
        validate('personal_id',entity)
        allowed={'operation_id','expected_revision','expected_presentation_revision','action'}
        if not isinstance(body,dict) or set(body)!=allowed or not isinstance(body.get('action'),str) or body['action'] not in {'archive','restore'} or type(body.get('expected_revision')) is not int or body['expected_revision']<1 or type(body.get('expected_presentation_revision')) is not int or body['expected_presentation_revision']<0:fail('source_presentation_invalid','Choose archive or restore for the current source version.')
        operation_id(body['operation_id']);command=digest({'entity':entity,**body})
        with self.store.transaction() as conn:
            prior=self._read(conn,'source-command/'+body['operation_id'])
            if prior:
                if prior['digest']!=command:fail('idempotency_conflict','This source command was already used for different data.',409)
                return deepcopy(prior['result'])
            current=self._read(conn,'source/'+entity)
            if current is None:fail('source_missing','This source is unavailable.',404)
            if current.get('project_id')!=self.store.project_id or current.get('owner_id')!=self.store.owner_id:fail('source_scope_denied','This source belongs to another scope.',403)
            state=self._read(conn,'source-presentation/'+entity) or {'revision':0}
            if current['revision']!=body['expected_revision'] or state['revision']!=body['expected_presentation_revision']:fail('source_revision_conflict','This source changed in another tab. Reload it before removing or restoring it.',409)
            self._write(conn,'source-presentation/'+entity,{'revision':state['revision']+1,'archived':body['action']=='archive'})
            result=self._metadata(self._presentation(conn,current))
            self._write(conn,'source-command/'+body['operation_id'],{'digest':command,'result':result})
            return deepcopy(result)
    def save(self,body):
        python=getattr(self.service,'local_python',None)
        if python is not None:python._mutation()
        allowed={'operation_id','id','expected_revision','name','kind','value','media_ref','items','schema','adapter','options','provenance'}
        if not isinstance(body,dict) or set(body)-allowed or not {'operation_id','name','kind'}<=set(body) or not isinstance(body['kind'],str) or body['kind'] not in KINDS or not isinstance(body['name'],str) or not 1<=len(body['name'].strip())<=240:fail('source_schema_invalid','Choose a name, supported source kind and operation ID.')
        operation_id(body['operation_id']);_json(body)
        entity=body.get('id');expected=body.get('expected_revision',0)
        if entity is not None:validate('personal_id',entity)
        if type(expected) is not int or expected<0 or entity is None and expected!=0:fail('source_revision_invalid','Provide the current expected revision, or zero for a new source.')
        options=checked_options(body.get('options'));kind=body['kind'];schema=body.get('schema')
        adapter=body.get('adapter')
        if adapter is not None:
            from spl.adapters import BUILTIN_ADAPTER_IDS
            if not isinstance(adapter,str) or adapter not in BUILTIN_ADAPTER_IDS:fail('source_adapter_unavailable','Select an existing SDK adapter. Unknown adapters are not automatically compatible.')
        if schema is not None:
            _local_schema(schema)
            try:Draft202012Validator.check_schema(schema)
            except SchemaError:fail('source_schema_invalid','Provide a valid JSON Schema.')
        payload_keys=set(body)&{'value','media_ref','items'}
        if payload_keys!={('media_ref' if kind=='file' else 'items' if kind=='files' else 'value')}:fail('source_schema_invalid','Provide exactly the payload required by the selected source kind.')
        if kind=='text' and not isinstance(body['value'],str):fail('source_value_invalid','A text source requires a text value.')
        if kind in {'value','text','json'} and schema is not None:
            try:invalid=next(Draft202012Validator(schema).iter_errors(body['value']),None)
            except (Unresolvable,RecursionError):fail('source_schema_invalid','A source schema reference is missing or recursive without a value boundary.')
            if invalid:fail('source_value_invalid','The value does not match the selected source schema.')
        refs=[]
        if kind=='file':refs=[body['media_ref']]
        elif kind=='files':
            if not isinstance(body['items'],list) or not body['items']:fail('source_value_invalid','Choose at least one file for the file set.')
            refs=[x if isinstance(x,str) else x.get('media_ref') if isinstance(x,dict) and set(x)=={'media_ref'} else None for x in body['items']]
        if any(not isinstance(ref,str) for ref in refs):fail('source_reference_invalid','Choose an uploaded file reference.')
        for ref in refs:
            with self.media.opened(ref,self.owner_scope):pass
        command=digest(body)
        # One transaction accepts a source revision and command receipt together.
        # New file grants are exact selected refs and are pinned for history.
        with self.media.lock,self.store.transaction() as conn:
            prior=self._read(conn,'source-command/'+body['operation_id'])
            if prior:
                if prior['digest']!=command:fail('idempotency_conflict','This source command was already used for different data.',409)
                return deepcopy(prior['result'])
            current=self._read(conn,'source/'+entity) if entity else None
            if entity and current is None:fail('source_missing','This source is unavailable.',404)
            if current and (current['project_id']!=self.store.project_id or current['owner_id']!=self.store.owner_id):fail('source_scope_denied','This source belongs to another scope.',403)
            if (current['revision'] if current else 0)!=expected:fail('source_revision_conflict','This source changed in another tab. Review the current version before replacing it.',409)
            entity=entity or new_id();revision=expected+1
            artifacts=[]
            for ref in refs:
                obj=self.media._resolve(conn,ref,self.owner_scope)
                # opened checks remain outside metadata transactions; stat-safe
                # availability is verified again before resolve/run.
                filename=self.media._filename(conn,ref,self.owner_scope)
                if filename is None and current:
                    previous=current.get('items',[]) if current['kind']=='files' else [current['artifact']] if current['kind']=='file' else []
                    filename=next((item.get('filename') for item in previous if item['media_ref']==ref),None)
                filename=filename or 'Source file'
                granted=self.media._new_ref(conn,obj['sha256'],self.owner_scope,pinned=True)
                self._write(conn,'media-filename/'+granted,{'version':1,'scope':list(self.owner_scope),'filename':filename})
                artifacts.append(dict(media_ref=granted,filename=filename,sha256=obj['sha256'],bytes=obj['bytes'],media_type=obj['media_type']))
            value=dict(schema_version=1,id=entity,revision=revision,name=body['name'].strip(),name_search=body['name'].strip().casefold(),kind=kind,schema=deepcopy(schema),adapter=adapter,options=options,
                       project_id=self.store.project_id,owner_id=self.store.owner_id,scope=dict(kind='selected_inputs',folder_access=False),created_at=time.time(),
                       provenance=dict(kind='explicit_owner_selection',previous_revision=expected or None,declared=deepcopy(body.get('provenance'))))
            if kind=='file':value['artifact']=artifacts[0];value['media_type']=artifacts[0]['media_type']
            elif kind=='files':value['items']=artifacts;value['media_type']='application/vnd.splime.file-set+json'
            else:value['value']=deepcopy(body['value']);value['media_type']='text/plain' if kind=='text' else 'application/json'
            value['identity_digest']=digest(value)
            self._write(conn,'source/'+entity+'/'+str(revision),value);self._write(conn,'source/'+entity,value)
            result={**deepcopy(value),'availability':dict(state='ready',missing_files=0,automatic_replay=False)}
            self._write(conn,'source-command/'+body['operation_id'],dict(digest=command,result=result))
            return result
    def resolve(self,ref,scope=None):
        if not isinstance(ref,dict) or set(ref)!={'source_id','revision'}:fail('source_reference_invalid','Select an exact source and revision.')
        saved=self.get(ref)
        if saved['availability']['state']!='ready':fail('source_unavailable','A saved source file is missing. Select a replacement as a new version.',409)
        if saved['kind'] in {'value','text','json'}:return deepcopy(saved['value'])
        items=[saved['artifact']] if saved['kind']=='file' else saved['items']
        target=self.owner_scope if scope is None else self.media._scope(scope)
        refs=[]
        for item in items:
            ref=item['media_ref'];display=item.get('display_filename')
            # A legacy display hint is transferred only into a new explicit
            # execution grant. Never rewrite the historical owner reference.
            if target!=self.owner_scope or display:
                ref=self.media.grant(ref,self.owner_scope,target,preserve_filename=True)['media_ref']
                if display:
                    with self.store.transaction() as conn:
                        self._write(conn,'media-filename/'+ref,{'version':1,'scope':list(target),'filename':display})
            refs.append(ref)
        return refs[0] if saved['kind']=='file' else refs
    def resolve_inputs(self,value,scope=None):
        if isinstance(value,dict):
            if set(value)=={'source_id','revision'}:return self.resolve(value,scope=scope)
            return {k:self.resolve_inputs(v,scope=scope) for k,v in value.items()}
        if isinstance(value,list):return [self.resolve_inputs(v,scope=scope) for v in value]
        return deepcopy(value)
    def snapshot_inputs(self,value):
        found={}
        def walk(node):
            if isinstance(node,dict):
                if set(node)=={'source_id','revision'}:
                    saved=self.get(node);found[(saved['id'],saved['revision'])]=self._metadata(saved)
                else:
                    for child in node.values():walk(child)
            elif isinstance(node,list):
                for child in node:walk(child)
        walk(value);return list(found.values())
    def preview(self,entity,revision=None,options=None):
        saved=self.get(entity,revision);options=checked_options({**saved.get('options',{}),**checked_options(options)})
        base=dict(schema_version=1,source_id=saved['id'],revision=saved['revision'],identity_digest=saved['identity_digest'],schema=saved['schema'],options=options,
                  availability=saved['availability'],is_preview=True,source_unchanged=True)
        if saved['availability']['state']!='ready':return dict(**base,kind='unavailable',issues=[dict(code='source_missing',message='A saved file is missing. Replace it explicitly to create a new version.')])
        if saved['kind']=='file':
            with self.media.opened(saved['artifact']['media_ref'],self.owner_scope) as (stream,_):result=file_preview(stream,saved['artifact'],options)
        elif saved['kind']=='files':result=dict(kind='files',items=saved['items'][:50],total=len(saved['items']),truncated=len(saved['items'])>50,issues=[])
        else:
            raw=_json(saved['value'])
            if saved['kind']=='text':result=dict(kind='text',text=saved['value'][:32768],truncated=len(saved['value'])>32768,issues=[])
            elif len(raw)<=32768:result=dict(kind='json',value=saved['value'],truncated=False,issues=[])
            else:result=dict(kind='json',text=raw[:32768].decode('utf-8',errors='ignore'),truncated=True,issues=[dict(code='json_preview_truncated',message='This is a partial JSON text sample, not a parsed complete value.')])
        return {**base,**result}
