"""Owner-reviewed model imports, managed copies and immutable provenance facts."""
from .workload_limits import current as workload_limits
from copy import deepcopy
from pathlib import Path
from threading import Event,Thread
import base64,binascii,fcntl,hashlib,io,json,os,re,shutil,socket,stat,time
from .local_python.environment import write_json
from .local_python.service import PythonFailure,operation_id
from .model_catalog import ModelError
from .validation import digest,new_id,validate
from .database import safe_directory
from .model_import_source import inspect_local,local_file,identity,pinned_hf,hf_metadata,error
from .task_import_facts import SUFFIXES,signature
from .model_import_profile import make_profile,metadata_summary,geometry

TERMINAL={'ready','failed','cancelled','deleted'}
UPLOAD_CHUNK_BYTES=32<<20
class ModelImports:
    def __init__(self,owner):
        self.owner=owner;self.root=owner.root/'imports';self.previews=owner.root/'import-previews'
        os.close(safe_directory(self.root));os.close(safe_directory(self.previews))
        self.uploads={};self.upload_root=self.root/'uploads';os.close(safe_directory(self.upload_root))
        self.upload_records=self.root/'upload-records';os.close(safe_directory(self.upload_records))
        for path in self.upload_records.glob('*.json'):
            saved=json.loads(path.read_text());validate('personal_id',saved['id'])
            if path.name!=saved['id']+'.json':error('import_record_invalid','An upload record has an invalid identity.')
            self.uploads[saved['id']]=saved
        self.jobs={};self.thread=None;self.current=None;self.stop=Event();self.transfer=None
        for path in self.root.glob('*.json'):
            saved=json.loads(path.read_text());validate('personal_id',saved['id'])
            if path.name!=saved['id']+'.json':error('import_record_invalid','An import record has an invalid identity.')
            if saved['state'] not in TERMINAL:
                saved.update(state='failed',error='Import interrupted. Preview the source again; no download or copy is replayed.')
                write_json(path,saved)
            self.jobs[saved['id']]=saved
        self.profile_snapshot={j['profile']['id']:deepcopy(j['profile']) for j in self.jobs.values() if j.get('profile')}
    def profiles(self,*,history=False):
        # Immutable copy-on-write publication avoids DB→model-owner lock inversion.
        snapshot=self.profile_snapshot
        return [deepcopy(p) for p in snapshot.values() if history or not p.get('deleted')]
    def view(self,job):
        saved=deepcopy(job)
        if saved.get('profile'):
            from spl.hardware import hardware
            from .local_ai import estimate
            limits=self.owner.service.host.policy()['limits'];p=saved['profile']
            p['fit']=estimate(p,hardware(),limits.get('model_context_tokens',4096),limits.get('model_slots',1))
        return saved
    def list(self):
        with self.owner.lock:return [self.view(j) for j in self.jobs.values()]
    def get(self,entity):
        validate('personal_id',entity)
        with self.owner.lock:
            if entity not in self.jobs:error('missing_entity','Model import not found.',404)
            return self.view(self.jobs[entity])
    def _save(self,job,**changes):
        with self.owner.lock:
            job.update(changes)
            from .telemetry_generation import preparation_marker,reconcile
            telemetry=getattr(self.owner.service,'telemetry',None)
            changed=preparation_marker(job,'import') if telemetry else False
            write_json(self.root/(job['id']+'.json'),job)
            if job.get('profile'):
                self.profile_snapshot={**self.profile_snapshot,job['profile']['id']:deepcopy(job['profile'])}
                search=getattr(self.owner.service,'search',None)
                if search:search.invalidate()
            saved=deepcopy(job) if changed else None
        if saved is not None:reconcile(saved,telemetry)
    def _cleanup_copied_uploads(self,job):
        # A verified managed copy no longer needs its temporary browser input,
        # even when runtime placement still needs the owner's decision.
        for file in job['review']['files']:
            if file.get('uploaded_filename') and Path(file['path']).parent==self.upload_root:
                try:
                    with self.owner.lock:
                        upload=self.uploads.get(Path(file['path']).stem)
                        if not upload or upload.get('file_identity')!=file['stat_identity']:
                            error('upload_changed','The temporary upload identity changed.',409)
                        if upload['state']=='imported' and upload.get('import_id')==job['id']:continue
                        self._remove_upload(upload)
                        self._save_upload(upload,state='imported',import_id=job['id'])
                except (OSError,PythonFailure):
                    self._save(job,cleanup_warning='The temporary browser upload copy was retained because its identity or storage changed. The verified managed copy is preserved.')
    def storage_check(self,managed,*,staging=0,existing_staging=0):
        limits=self.owner.service.host.policy()['limits'];used=self.owner.storage_bytes();free=shutil.disk_usage(self.owner.cache).free
        quota=limits['model_storage_quota_bytes'];reserve=limits['disk_reserve_bytes'];required=managed+staging
        quota_exceeded=(required>0 or existing_staging>0) and used+existing_staging+required>quota;disk_exceeded=free<required+reserve
        if not quota_exceeded and not disk_exceeded:return
        gib=lambda n:str(n)+' B' if n<1024 else format(n/1024,'.1f')+' KiB' if n<(1<<20) else format(n/(1<<20),'.1f')+' MiB' if n<(1<<30) else format(n/(1<<30),'.2f')+' GiB'
        message=('Model storage quota exceeded' if quota_exceeded else 'Insufficient free disk after the reserve')+'. Used '+gib(used)+' / limit '+gib(quota)+'. Existing staging '+gib(existing_staging)+'; new staging '+gib(staging)+' + managed copy '+gib(managed)+'. Free disk '+gib(free)+'; reserve '+gib(reserve)+'. Open Storage to review the limit, or choose compatible cached components. Source files are kept.'
        failure=PythonFailure('model_storage_limit',409,message)
        failure.details={'storage':{'used_bytes':used,'quota_bytes':quota,'existing_staging_bytes':existing_staging,'staging_bytes':staging,'managed_copy_bytes':managed,'free_disk_bytes':free,'reserve_bytes':reserve,'quota_exceeded':quota_exceeded,'disk_exceeded':disk_exceeded,'deduplicated_bytes':0}}
        raise failure
    def upload_start(self,value):
        self.owner.service.local_python._mutation()
        if (type(value) is not dict or not {'operation_id','filename','bytes'}<=set(value) or set(value)-{'operation_id','filename','bytes','task','purpose'} or not isinstance(value['filename'],str)
            or Path(value['filename']).name!=value['filename'] or Path(value['filename']).suffix.lower() not in SUFFIXES or len(value['filename'])>255
            or type(value['bytes']) is not int or not 24<=value['bytes']):error('invalid_import_file','Choose one GGUF file. Only its managed copy is uploaded to this computer.')
        operation_id(value['operation_id'])
        if 'purpose' in value and (value['purpose']!='projector' or Path(value['filename']).suffix.lower()!='.gguf' or 'task' in value):
            error('invalid_import_file','A projector upload is explicit GGUF data, not a standalone task model.')
        if 'task' in value and not isinstance(value['task'],str):error('invalid_import_task','Choose one supported task.')
        if value.get('task') or Path(value['filename']).suffix.lower()!='.gguf':
            from .task_contracts import contract
            contract(value.get('task'))
        with self.owner.lock:
            prior=next((u for u in self.uploads.values() if u['operation_id']==value['operation_id']),None)
            if prior:
                if prior['command_digest']!=digest(value):error('idempotency_conflict','This upload operation has different file details.',409)
                return self.upload_status(prior['id'])
            if any(u['state']=='uploading' for u in self.uploads.values()) or self.current and self.jobs[self.current]['state'] not in TERMINAL or self.owner.download_thread and self.owner.download_thread.is_alive():error('model_busy','Finish or cancel the current model transfer before uploading another file.',409)
            limits=self.owner.service.host.policy()['limits'];staging=sum(p.stat().st_size for p in self.upload_root.iterdir() if not p.is_symlink())
            self.storage_check(value['bytes'],staging=value['bytes'],existing_staging=staging)
            entity=new_id();extension=Path(value['filename']).suffix.lower();path=self.upload_root/(entity+extension)
            directory=safe_directory(self.upload_root)
            try:fd=os.open(path.name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=directory)
            finally:os.close(directory)
            try:stamp=identity(os.fstat(fd));os.fsync(fd)
            finally:os.close(fd)
            job={**value,'id':entity,'extension':extension,'command_digest':digest(value),'completed_bytes':0,'state':'uploading',
                 'file_identity':stamp,'created_at':time.time(),'max_chunk_bytes':UPLOAD_CHUNK_BYTES,'error':None}
            self.uploads[entity]=job;self._save_upload(job);return deepcopy(job)
    def _save_upload(self,job,**changes):
        job.update(changes);write_json(self.upload_records/(job['id']+'.json'),job)
    def _upload_file(self,job,*,write=False):
        directory=safe_directory(self.upload_root)
        try:fd=os.open(job['id']+job['extension'],(os.O_RDWR if write else os.O_RDONLY)|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=directory)
        finally:os.close(directory)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or identity(info)!=job['file_identity']:
                error('upload_changed','The temporary upload changed. Its data was retained; choose the original file again.',409)
            stream=os.fdopen(fd,'r+b' if write else 'rb');fd=None;return stream
        finally:
            if fd is not None:os.close(fd)
    def _remove_upload(self,job):
        # Remove only the exact owned inode. Never follow or remove a replacement.
        with self._upload_file(job) as stream:
            directory=safe_directory(self.upload_root)
            try:
                name=job['id']+job['extension']
                if identity(os.stat(name,dir_fd=directory,follow_symlinks=False))!=identity(os.fstat(stream.fileno())):
                    error('upload_changed','The temporary upload changed; no file was removed.',409)
                os.unlink(name,dir_fd=directory)
            finally:os.close(directory)
    def _upload(self,entity):
        validate('personal_id',entity)
        if entity not in self.uploads:error('upload_missing','This upload is unavailable. Choose the file again.',404)
        return self.uploads[entity],self.upload_root/(entity+self.uploads[entity].get('extension','.gguf'))
    def upload_status(self,entity):
        with self.owner.lock:
            job,_=self._upload(entity)
            if job['state'] in {'uploading','uploaded'}:
                try:
                    with self._upload_file(job):pass
                except (OSError,PythonFailure):
                    self._save_upload(job,state='failed',error='The temporary upload is unavailable or changed. Choose the original file again; no data was removed.')
            return deepcopy(job)
    def upload_list(self,operation=None):
        if operation is not None:operation_id(operation)
        with self.owner.lock:
            return [self.upload_status(u['id']) for u in self.uploads.values() if operation is None or u['operation_id']==operation]
    def upload_chunk(self,entity,value):
        self.owner.service.local_python._mutation()
        if type(value) is not dict or set(value)!={'offset','content_base64','sha256'} or type(value['offset']) is not int or value['offset']<0 or not isinstance(value['content_base64'],str) or len(value['content_base64'])>700000 or not isinstance(value['sha256'],str):error('invalid_upload_chunk','Provide one bounded file chunk and its exact offset and SHA256.')
        try:raw=base64.b64decode(value['content_base64'],validate=True)
        except (ValueError,binascii.Error):error('invalid_upload_chunk','Invalid file chunk encoding.')
        if not raw or len(raw)>524288 or hashlib.sha256(raw).hexdigest()!=value['sha256']:error('invalid_upload_chunk','File chunk identity or size is invalid.')
        return self.upload_binary(entity,raw,value['offset'],value['sha256'])
    def upload_binary(self,entity,raw,offset,sha256):
        self.owner.service.local_python._mutation()
        if not isinstance(raw,bytes):error('invalid_upload_chunk','Provide one bounded binary file chunk.')
        return self.upload_stream(entity,io.BytesIO(raw),offset,sha256,len(raw))
    def upload_stream(self,entity,incoming,offset,sha256,length):
        self.owner.service.local_python._mutation()
        if (type(length) is not int or not 1<=length<=UPLOAD_CHUNK_BYTES or type(offset) is not int or offset<0
            or not isinstance(sha256,str) or re.fullmatch('[a-f0-9]{64}',sha256) is None):
            error('invalid_upload_chunk','Provide a binary chunk up to 32 MiB with its exact offset and SHA256.')
        incoming.seek(0);hash=hashlib.sha256();count=0
        while raw:=incoming.read(min(1<<20,length-count+1)):
            count+=len(raw)
            if count>length:error('invalid_upload_chunk','The binary file chunk exceeds its declared size.')
            hash.update(raw)
        if count!=length or hash.hexdigest()!=sha256:error('invalid_upload_chunk','The binary file chunk identity or size is invalid.')
        incoming.seek(0);prefix=incoming.read(16);incoming.seek(0)
        with self.owner.lock:
            job,path=self._upload(entity);end=offset+length
            if job['state']!='uploading' or offset>job['completed_bytes'] or end>job['bytes']:error('upload_changed','The file chunk does not match the current upload offset or size.',409)
            if offset==0 and not signature(prefix,job.get('extension','.gguf')):error('invalid_import_file','This file is not a supported GGUF model. No model was copied or approved.')
            with self._upload_file(job,write=True) as stream:
                stream.seek(offset)
                if offset<job['completed_bytes']:
                    if end>job['completed_bytes']:error('upload_changed','A repeated file chunk changed.',409)
                    while raw:=incoming.read(1<<20):
                        if stream.read(len(raw))!=raw:error('upload_changed','A repeated file chunk changed.',409)
                else:
                    limits=self.owner.service.host.policy()['limits']
                    if shutil.disk_usage(self.upload_root).free<length+limits['disk_reserve_bytes']:
                        error('model_storage_limit','Free disk space above the reserve before resuming this upload.',409)
                    while raw:=incoming.read(1<<20):stream.write(raw)
                    stream.flush();os.fsync(stream.fileno())
                    self._save_upload(job,completed_bytes=end,file_identity=identity(os.fstat(stream.fileno())))
            return deepcopy(job)
    def upload_finish(self,entity):
        self.owner.service.local_python._mutation()
        with self.owner.lock:
            self.upload_status(entity)
            job,path=self._upload(entity)
            if job.get('purpose')=='projector':
                if job['state'] in {'uploaded','imported'}:return deepcopy(job)
                if job['state']!='uploading' or job['completed_bytes']!=job['bytes']:
                    error('upload_incomplete','Wait for the complete projector before reviewing it.',409)
                try:
                    with self._upload_file(job):pass
                    actual=inspect_local(str(path),projector=True,limits=workload_limits(self.owner.service))
                except PythonFailure as exc:
                    self._save_upload(job,state='failed',error=exc.public_message,error_code=exc.code);raise
                self._save_upload(job,state='uploaded',metadata=metadata_summary(actual['metadata']),error=None)
                return deepcopy(job)
            if job.get('review') and job['state'] in {'uploaded','imported'}:return deepcopy(job['review'])
            if job['state']!='uploading':error('upload_changed','This upload is no longer available for review. Check its saved status.',409)
            if job['completed_bytes']!=job['bytes']:error('upload_incomplete','Wait for the complete file before reviewing it.',409)
            try:
                with self._upload_file(job):pass
                review=self.preview({'path':str(path),**({'task':job['task']} if job.get('task') else {})})
            except PythonFailure as exc:
                self._save_upload(job,state='failed',error=exc.public_message,error_code=exc.code);raise
            review['files'][0]['uploaded_filename']=job['filename'];review['upload_id']=entity;review.pop('digest');review['digest']=digest(review)
            write_json(self.previews/(review['id']+'.json'),review);self._save_upload(job,state='uploaded',review=review,error=None);return deepcopy(review)
    def upload_cancel(self,entity):
        self.owner.service.local_python._mutation()
        with self.owner.lock:
            job,path=self._upload(entity)
            if any(j['state'] not in TERMINAL and any(f.get('path')==str(path) for f in j['review']['files']) for j in self.jobs.values()):error('model_busy','This upload is being copied into its approved managed import. Wait for that import to finish.',409)
            if job['state'] in {'uploading','uploaded','failed'}:
                try:self._remove_upload(job)
                except FileNotFoundError:pass
                except (OSError,PythonFailure):
                    self._save_upload(job,cleanup_warning='The temporary upload was retained because its identity or storage changed.')
                self._save_upload(job,state='cancelled')
            return deepcopy(job)

    def analyze_hf(self,value):
        self.owner.service.local_python._mutation()
        from .model_import_discovery import discover_hf
        return discover_hf(value,cache=self.owner.cache)

    def discover_vision(self,value):
        self.owner.service.local_python._mutation()
        from .model_vision import discover
        return discover(self,value)

    def _hf_metadata(self,value):return hf_metadata(value)
    def _preview_fit(self,files,metadata):
        from spl.hardware import hardware
        from .local_ai import estimate
        limits=self.owner.service.host.policy()['limits'];weights=sum(f['bytes'] for f in files)
        from .model_import_profile import memory_geometry,import_memory_margin
        memory=memory_geometry(metadata) if metadata else {'kv_bytes_per_token':None,'recurrent_bytes':None,'unknown_memory_terms':['kv_bytes','recurrent_bytes']}
        profile={'bytes':weights,**memory,'compatibility_unknown':memory['kv_bytes_per_token'] is None,
            'origin':'imported','quantization':'Not assessed','estimate_margin_bytes':import_memory_margin({})}
        return estimate(profile,hardware(),limits.get('model_context_tokens',4096),limits.get('model_slots',1))
    @staticmethod
    def _weight_components(base):
        components=base.get('components')
        if isinstance(components,list):return [c for c in components if isinstance(c,dict) and c.get('role')=='weights']
        # Legacy GGUF imports recorded only their required weight files. This
        # fallback applies to a NEW explicit review, never to their runtime or
        # top-level record-only projector metadata.
        return [{'role':'weights',**deepcopy(f),'format':'gguf'} for f in base.get('files',[])
            if isinstance(f,dict) and f.get('role','weights')=='weights'
            and (f.get('format')=='gguf' or f.get('format') is None and str(f.get('name','')).lower().endswith('.gguf'))
            and not re.search(r'mmproj|projector',str(f.get('name','')),re.I)]
    def _existing_profile(self,entity):
        # New explicit reuse review reads the saved import contract itself;
        # older profiles need not be rewritten/normalized to become a source.
        imported=self.profile_snapshot.get(entity)
        return deepcopy(imported) if imported is not None else self.owner.profile(entity)
    def _existing_weights(self,entity):
        """Review already installed GGUF data, without copying or approving it."""
        if not isinstance(entity,str):error('invalid_import_source','Choose an installed model profile.')
        base=self._existing_profile(entity);installed=self.owner.models.get(entity,{})
        if base.get('deleted') or installed.get('state')!='ready' or installed.get('hash_verified') is not True or 'chat' not in base.get('tasks',{}):
            error('import_component_missing','Set up and verify the existing chat weights before reusing them in a new profile.',409)
        engine=base.get('engine') or ({'id':'llama.cpp'} if base.get('origin')=='imported' and base.get('kind')=='chat' else {})
        if engine.get('id')!='llama.cpp':error('import_component_incompatible','This projector import requires an existing llama.cpp GGUF chat profile.')
        components=self._weight_components(base)
        if not components or any(c.get('format')!='gguf' for c in components):
            error('import_component_incompatible','The existing profile needs verified GGUF weights for this import.')
        files=[]
        from .model_facts import gguf
        for index,component in enumerate(components):
            if not any(all(f.get(k)==component.get(k) for k in ('name','sha256','bytes')) for f in base.get('files',[])):
                error('import_component_incompatible','The existing weight component does not match its required file manifest.',409)
            shared_file={k:v for k,v in component.items() if k!='import_id'}
            shared_path=self.owner._artifact(shared_file)
            path=shared_path if shared_path.is_file() and not shared_path.is_symlink() else self.owner._artifact(component)
            split={'index':index,'count':len(components)} if len(components)>1 else None
            with local_file(str(path),allowed_suffixes={path.suffix}) as (stream,stamp):
                if int(stamp['bytes'])!=component['bytes']:error('import_source_changed','The existing weights changed. Set up and review them again.',409)
                try:metadata=metadata_summary(gguf(stream,imported=True,limits=workload_limits(self.owner.service),split=split))
                except ModelError:error('import_component_incompatible','The existing weights do not contain supported GGUF metadata.')
                if identity(os.fstat(stream.fileno()))!=stamp:error('import_source_changed','The existing weights changed during review.',409)
            # A new reference uses the content-addressed blob, never the old
            # import directory which its owner may explicitly remove later.
            shared={k:deepcopy(v) for k,v in component.items() if k not in ('import_id','optional')}
            files.append({'kind':'cached_component','role':'weights','filename':component['name'],'managed_name':component['name'],
                'path':str(path),'stat_identity':stamp,'bytes':component['bytes'],'sha256':component['sha256'],
                'existing_profile_id':entity,'existing_profile_revision':base['revision'],
                'component':shared,'metadata':metadata,**({'split':split} if split else {})})
        return files,base
    def _check_existing(self,file):
        if file.get('catalog_component'):
            from .model_vision import check_catalog_component
            check_catalog_component(self,file)
            return
        base=self._existing_profile(file['existing_profile_id']);installed=self.owner.models.get(base['id'],{})
        role=file.get('role','weights')
        components=self._weight_components(base) if role=='weights' else [c for c in base.get('components',[]) if isinstance(c,dict) and c.get('role')==role]
        if (base.get('deleted') or base['revision']!=file['existing_profile_revision'] or installed.get('state')!='ready'
            or installed.get('hash_verified') is not True or not any(all(c.get(k)==file['component'].get(k) for k in ('name','sha256','bytes')) for c in components)
            or not any(all(c.get(k)==file['component'].get(k) for k in ('name','sha256','bytes')) for c in base.get('files',[]))):
            error('import_source_changed','The reviewed existing model changed or is no longer available. Review it again.',409)
        with local_file(file['path'],file['stat_identity'],allowed_suffixes={Path(file['path']).suffix}):pass
    def preview(self,value):
        self.owner.service.local_python._mutation()
        if type(value) is not dict:error('invalid_import_source','Choose a local file or a pinned public repository.')
        upload=None;projector_upload=None;recommended_projector=None;vision_recommendation=None
        if 'vision_recommendation_id' in value:
            if not value.get('existing_profile_id') or value.get('projector_path') or value.get('projector_upload_id'):
                error('invalid_import_source','Choose one reviewed vision recommendation or one explicit projector file.')
            from .model_vision import selected
            recommended_projector,vision_recommendation=selected(self,value['vision_recommendation_id'],value['existing_profile_id'])
        if 'projector_upload_id' in value:
            if 'projector_path' in value:error('invalid_import_source','Choose one explicit projector path or uploaded projector handle.')
            projector_upload,path=self._upload(value['projector_upload_id'])
            if projector_upload.get('purpose')!='projector' or projector_upload['state']!='uploaded':
                error('import_projector_upload','Choose a completed explicit projector upload, not a weights upload.',409)
            with self._upload_file(projector_upload):pass
            value={**{k:v for k,v in value.items() if k!='projector_upload_id'},'projector_path':str(path)}
        if 'upload_id' in value:
            if set(value)-{'upload_id','projector_path','template','task'}:error('invalid_import_source','Choose the accepted file handle and optional import details.')
            upload,path=self._upload(value['upload_id'])
            if upload.get('purpose')=='projector':error('import_weights_upload','Choose a weights upload as the model source, not a projector handle.',409)
            if upload['state']!='uploaded':error('upload_incomplete','Finish receiving the selected file before reviewing it.',409)
            with self._upload_file(upload):pass
            value={**{k:v for k,v in value.items() if k!='upload_id'},'path':str(path)}
        if value.get('task') is not None:
            if not isinstance(value['task'],str):error('invalid_import_task','Choose one supported task.')
            from .task_contracts import contract
            contract(value['task'])
        if 'bundle' in value:
            from .task_import_bundle import preview
            return preview(self,value)
        source_name=value.get('path',value.get('filename',''))
        if not source_name and isinstance(value.get('filenames'),list) and value['filenames']:source_name=value['filenames'][0]
        if value.get('task') in {'image.generate','image.edit','image.upscale','tts.speak','audio.diarize','asr.transcribe','ocr.document','image.remove_background','text.rerank','vision.describe'} and str(source_name).lower().endswith('.gguf') and not (value.get('task')=='vision.describe' and value.get('projector_path')):
            error('import_bundle_required','This task GGUF needs a supported adapter bundle and its required components, such as encoder and VAE. Choose Task adapter bundle. The extension does not establish an architecture; no chat template is required for an image task.')
        template=value.get('template')
        if template is not None and (not isinstance(template,str) or not 1<=len(template.encode())<=workload_limits(self.owner.service)['template_bytes'] or '\0' in template):
            error('invalid_import_template','The explicit Jinja template exceeds the selected workload profile template byte budget, or contains NUL. Review the budget in Resources. It is data for llama.cpp, not Python.')
        if 'existing_profile_id' in value:
            if set(value)-{'existing_profile_id','projector_path','vision_recommendation_id','template','task'} or not (value.get('projector_path') or recommended_projector):
                error('invalid_import_source','Choose existing verified GGUF weights and an explicit projector for the new profile.')
            files,base=self._existing_weights(value['existing_profile_id'])
            files.append(recommended_projector or {**inspect_local(value['projector_path'],projector=True,limits=workload_limits(self.owner.service)),'role':'projector'})
            if files[-1].get('metadata'):files[-1]['metadata']=metadata_summary(files[-1]['metadata'])
            from .model_vision import license_label
            metadata=files[0]['metadata'];license=license_label(base.get('license'))
            if vision_recommendation:
                component_license=license_label(vision_recommendation.get('license'))
                if component_license!=license:
                    license='Weights: '+str(license or 'Not provided')+' · Vision: '+component_license
                    if len(license)>256:license='Multiple licenses — review component licenses'
        elif 'path' in value:
            if set(value)-{'path','projector_path','template','task'}:error('invalid_import_source','Choose a file, optional projector file and optional Jinja text.')
            weights=inspect_local(value['path'],limits=workload_limits(self.owner.service));files=[{**weights,'role':'weights'}]
            if value.get('projector_path'):files.append({**inspect_local(value['projector_path'],projector=True,limits=workload_limits(self.owner.service)),'role':'projector'})
            metadata=metadata_summary(weights['metadata'])
            files=[{**f,'metadata':metadata_summary(f['metadata'])} for f in files]
            license=metadata['facts'].get('general.license')
        else:
            pinned_hf(value);remote=self._hf_metadata(value);files=remote['files'];metadata=None;license=remote['license']
        task=value.get('task')
        if any(f.get('role')=='projector' for f in files) and task not in (None,'chat','vision.describe'):
            error('import_projector_task','An explicit GGUF projector is for chat with images or image description; choose a separate supported adapter for other tasks.')
        suffix=Path(files[0]['filename']).suffix.lower()
        if suffix!='.gguf':
            from .task_contracts import contract
            if task in {'chat','text.embed'}:error('invalid_import_task','Select the task implemented by these data files.')
            contract(task)
        if upload:files[0]['uploaded_filename']=upload['filename']
        if projector_upload:
            next(f for f in files if f.get('role')=='projector')['uploaded_filename']=projector_upload['filename']
        saved={'id':new_id(),'task':task,'risk_tier':'C' if suffix in {'.pt','.bin','.ckpt'} else 'A' if suffix=='.gguf' else 'B','files':files,'metadata':metadata,'total_bytes':sum(f['bytes'] for f in files if f.get('kind')!='cached_component'),
            'inspection_limits':workload_limits(self.owner.service),'template':template,'license':license or 'Not provided','created_at':time.time(),'fit':self._preview_fit(files,metadata),
            'notice':'Imported — not catalog-signed. Review source, license and ancestry. Runtime support is unmeasured until qualification.'}
        if any(f.get('kind')=='cached_component' for f in files):saved['reused_bytes']=sum(f['bytes'] for f in files if f.get('kind')=='cached_component' and not f.get('requires_verification'))
        if any(f.get('requires_verification') for f in files):saved['cached_candidate_bytes']=sum(f['bytes'] for f in files if f.get('requires_verification'))
        if projector_upload:saved['projector_upload_id']=projector_upload['id']
        if upload:saved['upload_id']=upload['id']
        if vision_recommendation:
            saved['vision_recommendation']=vision_recommendation
            saved['component_licenses']={'weights':license_label(base.get('license')),'projector':license_label(vision_recommendation.get('license'))}
        saved['digest']=digest(saved)
        if upload:
            with self.owner.lock:
                if upload['state']!='uploaded':error('upload_changed','The selected upload changed before review. Check its saved status.',409)
                with self._upload_file(upload):pass
                write_json(self.previews/(saved['id']+'.json'),saved);self._save_upload(upload,review=saved,error=None)
        else:write_json(self.previews/(saved['id']+'.json'),saved)
        return deepcopy(saved)
    def _review(self,value):
        validate('personal_id',value['preview_id']);path=self.previews/(value['preview_id']+'.json')
        if not path.is_file():error('import_preview_missing','Preview this source before importing.',409)
        saved=json.loads(path.read_text());proof={k:v for k,v in saved.items() if k!='digest'}
        if saved['digest']!=value['preview_digest'] or digest(proof)!=saved['digest']:
            error('import_preview_changed','The source review changed. Preview and review it again.',409)
        return saved
    def _runtime_staging_bytes(self,review):
        if review.get('bundle'):return 0
        # A new profile containing only existing verified roles adds no model
        # data. Match ordinary all-cached setup instead of charging the same
        # runtime again. Presence is only a reservation hint: setup still hashes
        # every runtime artifact before reuse and rechecks quota/disk on a miss.
        if review['total_bytes']==0 and all(f['kind']=='cached_component' for f in review['files']):
            from .gpu_runtime import runtime_files
            files=runtime_files(self.owner.snapshot['runtime'])
            if all(not self.owner._artifact(f).is_symlink() and self.owner._artifact(f).is_file()
                and self.owner._artifact(f).stat().st_size==f['bytes'] for f in files):return 0
        return self.owner.snapshot['runtime']['bytes']*4
    def create(self,value):
        self.owner.service.local_python._mutation()
        if type(value) is not dict or not {'operation_id','preview_id','preview_digest','name','lineage','license','consent'}<=set(value) or set(value)-{'operation_id','preview_id','preview_digest','name','lineage','license','consent','capacity_warning_ack','placement','confirmations'} or value.get('consent') is not True:
            error('consent_required','Review the exact files, size, license and lineage before importing.',403)
        operation_id(value['operation_id'])
        if 'capacity_warning_ack' in value and type(value['capacity_warning_ack']) is not bool:error('import_definition_invalid','The capacity warning acknowledgement must be a boolean.')
        if (not isinstance(value['name'],str) or not 1<=len(value['name'])<=100
            or not isinstance(value['license'],str) or not 1<=len(value['license'])<=256
            or type(value['lineage']) is not list or len(value['lineage'])>16):error('import_definition_invalid','Use a name, license label and at most16 ancestry records.')
        for item in value['lineage']:
            if (type(item) is not dict or set(item)!={'kind','name','revision','evidence_url'}
                or item['kind'] not in {'original','modification','quantization'}
                or not isinstance(item['name'],str) or not 1<=len(item['name'])<=256
                or item['revision'] is not None and (not isinstance(item['revision'],str) or not 1<=len(item['revision'])<=256)
                or item['evidence_url'] is not None and (not isinstance(item['evidence_url'],str) or not item['evidence_url'].startswith('https://') or len(item['evidence_url'])>2048)):
                error('import_lineage_invalid','Each ancestry item needs a kind, name, optional revision and HTTPS evidence URL. No URL is opened.')
        with self.owner.service.local_python.lock,self.owner.lock:
            prior=next((j for j in self.jobs.values() if j['operation_id']==value['operation_id']),None)
            if prior:
                if prior['command_digest']!=digest(value):error('idempotency_conflict','This operation ID has different import inputs.',409)
                return self.view(prior)
            review=self._review(value)
            if value.get('placement','docker') not in {'docker','host'} or type(value.get('confirmations',[])) is not list or any(not isinstance(c,str) for c in value.get('confirmations',[])):error('invalid_schema','Review a placement and its exact confirmations.')
            if review['risk_tier']=='C' and value.get('placement','docker')=='host' and 'host_executable_model_code' not in value.get('confirmations',[]):error('placement_consent_required','Executable model formats require an explicit level C host confirmation.',403)
            if value.get('placement')=='host' and 'host_not_isolated' not in value.get('confirmations',[]):error('placement_consent_required','Confirm that this runtime runs outside Docker with your user permissions.',403)
            if review.get('task')!='text.embed' and review['files'][0]['filename'].lower().endswith('.gguf') and review['metadata'] and not review['metadata']['template_digest'] and not review['template']:
                error('import_template_required','This GGUF has no embedded chat template. Preview it with explicit Jinja text before importing.')
            for file in review['files']:
                if file['kind']=='local_file':
                    with local_file(file['path'],file['stat_identity']):pass
                elif file['kind']=='cached_component' and file.get('existing_profile_id'):self._check_existing(file)
            if any(u['state']=='uploading' for u in self.uploads.values()) or self.thread and self.thread.is_alive() or self.owner.download_thread and self.owner.download_thread.is_alive():
                error('model_busy','Finish or cancel the current model transfer first.',409)
            limits=self.owner.service.host.policy()['limits'];required=review['total_bytes']+self._runtime_staging_bytes(review)
            self.storage_check(required)
            fit=self._preview_fit(review['files'],review['metadata'])
            if fit['capacity']['status']=="Won't fit on this computer" and value.get('capacity_warning_ack') is not True:
                error('capacity_warning_required',"Won't fit on this computer. Confirm explicitly to copy or download these files; the model cannot run within this machine's memory estimate.",409)
            entity=new_id();job={'id':entity,'operation_id':value['operation_id'],'command_digest':digest(value),'review':review,
                'name':value['name'],'lineage':deepcopy(value['lineage']),'license':value['license'],'capacity_warning_ack':value.get('capacity_warning_ack',False),'state':'copying' if review['files'][0]['kind'] in {'local_file','cached_component'} else 'downloading',
                'completed_bytes':0,'total_bytes':review['total_bytes'],'created_at':time.time(),'error':None,'profile':None}
            job.update(placement=value.get('placement'),confirmations=deepcopy(value.get('confirmations',[])))
            self.jobs[entity]=job;self.current=entity;self.stop.clear();self._save(job)
            self.thread=Thread(target=self._copy,args=(job,),name='model-import',daemon=True)
            try:self.thread.start()
            except RuntimeError:
                self._save(job,state='failed',error='The import worker could not start. No source was copied.');raise
            return self.view(job)
    def managed(self,entity):
        validate('personal_id',entity)
        root=self.owner.cache/'imports'
        if root.is_symlink():error('import_cache_invalid','The managed import directory must not be a symbolic link.')
        path=root/entity
        if path.is_symlink():error('import_cache_invalid','The managed import directory must not be a symbolic link.')
        return path
    def template_path(self,profile):
        entity=profile['id'].removeprefix('import-');path=self.managed(entity)/'chat.jinja'
        # Explicit templates are bounded data passed only to native Jinja.
        fd=None
        try:
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            info=os.fstat(fd);maximum=profile.get('template_bytes') or 65536
            if not stat.S_ISREG(info.st_mode) or not 1<=info.st_size<=maximum:error('import_template_changed','The imported template is unavailable or changed.',409)
            with os.fdopen(fd,'rb') as stream:
                fd=None;raw=stream.read(maximum+1)
            if hashlib.sha256(raw).hexdigest()!=profile['template_sha256']:
                error('import_template_changed','The imported template changed. Preview a new import.',409)
        except OSError:error('import_template_changed','The imported template is unavailable. Preview a new import.',409)
        finally:
            if fd is not None:os.close(fd)
        return path
    def runtime_observed(self,profile,props):
        entity=profile.removeprefix('import-')
        with self.owner.lock:
            job=self.jobs[entity];model=job['profile'];build=props.get('build_info')
            if len(json.dumps(build))>4096:build='Native build details exceeded the recording limit'
            model['selected_runtime']={**model['selected_runtime'],'runtime_self_test':'Native load and template observed; qualification required',
                'build_info':build,'observed_template_sha256':hashlib.sha256(str(props.get('chat_template')).encode()).hexdigest(),'observed_at':time.time()}
            self._save(job)

    def _reuse_cached(self,job,file,target,total):
        """Copy and verify one ordinary cache candidate without modifying it."""
        format=Path(file['filename']).suffix.lower().removeprefix('.')
        cached=self.owner._artifact({'name':file['filename'],'format':format,'bytes':file['bytes'],'sha256':file['sha256']})
        if cached==target or not cached.is_file() or cached.is_symlink() or cached.stat().st_size!=file['bytes'] or target.exists() or target.is_symlink():return False
        h=hashlib.sha256();count=0;last=0
        with local_file(str(cached),allowed_suffixes={cached.suffix}) as (source,stamp),target.open('xb') as output:
            owned=identity(os.fstat(output.fileno()))
            self._save(job,transfer_state='verifying_cache',partial_identity={**job.get('partial_identity',{}),target.name:owned})
            while raw:=source.read(1<<20):
                if self.stop.is_set():return False
                output.write(raw);h.update(raw);count+=len(raw)
                if time.monotonic()-last>.2:self._save(job,completed_bytes=total+count);last=time.monotonic()
            output.flush();os.fsync(output.fileno())
            if identity(os.fstat(source.fileno()))!=stamp:error('import_cache_changed','The cached source changed while it was being verified. No model was approved.',409)
        if count==file['bytes'] and h.hexdigest()==file['sha256']:
            self._save(job,reused_bytes=job.get('reused_bytes',0)+count,transfer_state='cached_copy_verified');return True
        # Only the inode just created by this operation is eligible for removal.
        info=target.lstat()
        if stat.S_ISREG(info.st_mode) and str(info.st_dev)==owned['device'] and str(info.st_ino)==owned['inode']:target.unlink()
        else:error('import_managed_changed','The managed copy changed during cache verification. No file was removed.',409)
        return False

    def _copy(self,job):
        try:
            if job['review'].get('bundle'):
                from .task_import_bundle import copy
                copy(self,job);return
            os.close(safe_directory(self.owner.cache/'imports'))
            directory=self.managed(job['id']);os.close(safe_directory(directory))
            with (self.owner.cache/'download.lock').open('a') as transfer:
                fcntl.flock(transfer,fcntl.LOCK_EX)
                # Check raw catalog cache before adopting any role references.
                # A failed/cancelled checksum leaves existing models untouched.
                for file in job['review']['files']:
                    if file.get('catalog_component'):
                        from .model_vision import verify_catalog_component
                        if not verify_catalog_component(self,job,file):
                            self._save(job,state='cancelled',error='Import cancelled. Existing cached files are kept.');return
                completed=[];checkpoint=[];total=0
                for file in job['review']['files']:
                    if self.stop.is_set():break
                    name=file.get('managed_name') or ('weights'+Path(file['filename']).suffix.lower() if file['role']=='weights' else 'projector.gguf');target=directory/name
                    prior=next((f for f in job.get('completed_files',[]) if f.get('filename')==file['filename'] and f.get('role')==file['role']),None)
                    if file['kind']=='cached_component':
                        self._check_existing(file)
                        blobs=getattr(self.owner.service,'blobs',None)
                        if blobs is None:error('import_component_missing','The shared component store is unavailable. Set up and review the model again.',409)
                        shared=blobs.adopt('import-'+job['id'],file['component'],Path(file['path']))
                        # adopt uses the existing content-addressed store; no
                        # new weights copy is made in this import directory.
                        saved={**deepcopy(file),'shared_path':str(shared)}
                    elif prior:
                        # Saved completion is only a pointer to owned data; verify
                        # its identity again before skipping an unavailable source.
                        if (target.is_symlink() or not target.is_file() or target.stat().st_size!=file['bytes']
                            or any(prior.get(k)!=file.get(k) for k in ('repo','revision','source','path','stat_identity','bytes','split'))
                            or prior.get('managed_name')!=name):
                            error('import_managed_changed','The completed managed file is missing or changed. Its import cannot resume from this saved completion.',409)
                        h=hashlib.sha256();count=0;last=0
                        with local_file(str(target),allowed_suffixes={target.suffix}) as (source,stamp):
                            while chunk:=source.read(1<<20):
                                if self.stop.is_set():break
                                h.update(chunk);count+=len(chunk)
                                if time.monotonic()-last>.2:self._save(job,state='verifying',completed_bytes=total+count);last=time.monotonic()
                            if identity(os.fstat(source.fileno()))!=stamp:error('import_managed_changed','The managed file changed during verification.',409)
                        if self.stop.is_set():break
                        if h.hexdigest()!=prior['sha256'] or file.get('sha256') and h.hexdigest()!=file['sha256']:
                            error('import_managed_changed','The managed file no longer matches its saved SHA256. No source was copied.',409)
                        saved=deepcopy(prior)
                    elif file['kind']=='local_file':
                        if target.exists() or target.is_symlink():
                            # An interrupted local copy is owned by this job only
                            # when its exact inode was recorded before any bytes.
                            stamp=job.get('partial_identity',{}).get(name)
                            info=target.lstat()
                            if (not stamp or not stat.S_ISREG(info.st_mode) or str(info.st_dev)!=stamp['device'] or str(info.st_ino)!=stamp['inode']):
                                error('import_managed_changed','An unrecognized managed file blocks resuming this copy. No data was removed.',409)
                            target.unlink()
                        h=hashlib.sha256();last=0
                        with local_file(file['path'],file['stat_identity']) as (source,stamp),target.open('xb') as out:
                            self._save(job,partial_identity={**job.get('partial_identity',{}),name:identity(os.fstat(out.fileno()))})
                            count=0
                            while chunk:=source.read(1<<20):
                                if self.stop.is_set():break
                                h.update(chunk);out.write(chunk);count+=len(chunk)
                                if time.monotonic()-last>.2:self._save(job,completed_bytes=total+count);last=time.monotonic()
                            out.flush();os.fsync(out.fileno())
                            if identity(os.fstat(source.fileno()))!=stamp:error('import_source_changed','Source changed while copying. No model was approved.',409)
                        if self.stop.is_set():break
                        if count!=file['bytes']:error('import_source_changed','Source size changed while copying.',409)
                        saved={**file,'sha256':h.hexdigest()}
                    else:
                        from .native_artifacts import NativeArtifacts
                        owner=self.owner
                        # Reuse the existing bounded HTTPS/range/hash implementation;
                        # this transfer adapter changes only the owned destination/state.
                        manager=self
                        class Transfer(NativeArtifacts):
                            artifact_transport_factory=owner.artifact_transport_factory
                            cache=owner.cache;cancel_download=manager.stop;response=None
                            def _artifact(self,f):return target
                            def _state(self,**changes):
                                manager._save(job,completed_bytes=total+changes.get('downloaded_bytes',0),transfer_state=changes.get('state','downloading'))
                        reused=self._reuse_cached(job,file,target,total)
                        if self.stop.is_set():break
                        channel=Transfer();self.transfer=channel
                        result=target if reused else channel._fetch({'name':name,'format':Path(file['filename']).suffix.lower().removeprefix('.'),'bytes':file['bytes'],'sha256':file['sha256'],'sources':[file['source']]},weights=True)
                        self.transfer=None
                        if result is None:break
                        saved=deepcopy(file)
                    if file['kind']=='cached_component':metadata=deepcopy(file['metadata'])
                    else:
                        actual=inspect_local(str(target),projector=file['role']=='projector',limits=job['review'].get('inspection_limits') or workload_limits(self.owner.service),split=file.get('split'));metadata=metadata_summary(actual['metadata'])
                    if file.get('metadata') and metadata['metadata_digest']!=file['metadata']['metadata_digest']:
                        error('import_source_changed','Copied GGUF metadata does not match the reviewed source.',409)
                    checkpoint.append({**file,'managed_name':name,'sha256':saved['sha256'],'metadata':metadata})
                    if file.get('uploaded_filename'):saved={**saved,'kind':'browser_upload','filename':file['uploaded_filename']}
                    completed.append({**saved,'metadata':metadata})
                    if file['kind']!='cached_component':total+=file['bytes']
                    changes={'completed_bytes':total,'completed_files':deepcopy(checkpoint)}
                    if file['kind']=='cached_component':changes['reused_bytes']=sum(f['bytes'] for f in completed if f.get('kind')=='cached_component')
                    self._save(job,**changes)
                if self.stop.is_set():self._save(job,state='cancelled',error='Import cancelled. Partial managed files remain until you remove this import.');return
                if len(completed)!=len(job['review']['files']):error('import_incomplete','The managed import is incomplete.')
                weight_files=[f for f in completed if f['role']=='weights']
                if len(weight_files)>1:
                    declared=weight_files[0]['metadata']['split']['total_tensors']
                    if (any(f['metadata']['split']['total_tensors']!=declared for f in weight_files)
                        or sum(f['metadata']['tensor_count'] for f in weight_files)!=declared):
                        error('gguf_split_invalid','GGUF shards disagree about their complete tensor set. No model was approved.')
                template=None
                if job['review']['template']:
                    raw=job['review']['template'].encode();(directory/'chat.jinja').write_bytes(raw)
                    template={'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}
                weights=completed[0]
                if weights['metadata']['format']!='GGUF' and not weights['filename'].lower().endswith('.gguf'):
                    from .task_import_facts import profile as task_profile
                    profile=task_profile(job,weights)
                    self._cleanup_copied_uploads(job)
                    self._save(job,profile=profile,state='ready',managed_path=str(directory/profile['files'][0]['name']))
                    data={'profile_id':profile['id'],'state':'needs_setup','hash_verified':True,'model_path':job['managed_path'],'error':profile['approval_notice']}
                    self.owner.models[profile['id']]=data;write_json(self.owner.root/('model-'+profile['id']+'.json'),data)
                    return
                if job['review'].get('task')!='text.embed' and not weights['metadata']['template_digest'] and not template:
                    error('import_template_required','This GGUF has no chat template. Preview it with explicit Jinja text.')
                projector=next((f for f in completed if f['role']=='projector'),None)
                profile=make_profile(job['id'],job['name'],weights,weights['metadata'],job['lineage'],job['license'],template=template,projector=projector,runtime=self.owner.snapshot['runtime'],task=job['review'].get('task') or 'chat',weight_files=weight_files)
                self._save(job,profile=profile,state='setting_up',managed_path=str(self.owner._artifact(profile['files'][0])))
                self._cleanup_copied_uploads(job)
            if self.stop.is_set():self._save(job,state='cancelled');return
            if job.get('placement') is None:
                # Older clients may copy data, but cannot implicitly approve a
                # host runtime. Its next step is the same placement wizard.
                data={'profile_id':profile['id'],'state':'needs_setup','hash_verified':True,'model_path':job['managed_path'],'error':'Choose and confirm where this model should run in Models → Set up.'}
                from .local_ai import verified_component_paths
                roles=verified_component_paths(profile,[str(self.owner._artifact(f)) for f in profile['files']])
                if roles:data['task_components']=roles
                self.owner.models[profile['id']]=data;write_json(self.owner.root/('model-'+profile['id']+'.json'),data)
                self._save(job,state='ready');return
            self.owner.service.placements.choose('llama.cpp',{'placement':job['placement'],'risk_tier':'A','confirmations':job['confirmations'],'engine_version':'b12722','scope':'profile:'+profile['id']})
            self.owner.download({'profile_id':profile['id'],'catalog_digest':self.owner.digest,'consent':True,'capacity_warning_ack':job['capacity_warning_ack']})
            while True:
                status=self.owner.model(profile['id'])
                if self.stop.is_set():
                    if self.owner.download_id==profile['id']:self.owner.pause()
                    self._save(job,state='cancelled',error='Import cancelled. Remove managed files explicitly.');return
                if status['state']=='ready':
                    self._save(job,state='ready')
                    return
                if status['state'] in {'failed','paused'}:
                    error('import_setup_failed','The files were copied, but runtime setup did not finish: '+str(status.get('error') or status['state']))
                self.stop.wait(.05)
        except (OSError,ValueError,KeyError,ModelError,PythonFailure) as exc:
            self._save(job,state='cancelled' if self.stop.is_set() else 'failed',error_code=getattr(exc,'code','import_failed'),error=getattr(exc,'public_message','The model import did not complete. Preview the source again.'))
    def retry(self,entity):
        self.owner.service.local_python._mutation();validate('personal_id',entity)
        with self.owner.service.local_python.lock,self.owner.lock:
            job=self.jobs.get(entity)
            if job is None:error('missing_entity','Model import not found.',404)
            if job['state']=='deleted':error('import_deleted','This import was removed. Preview a source to create a new import.',409)
            if job['state'] not in {'failed','cancelled'}:return self.view(job)
            if job.get('repair') and job['repair'].get('state')!='succeeded':
                return self.repair(entity,{'operation_id':new_id(),'component_name':job['repair']['component_name'],'path':job['repair']['path']})
            if any(u['state']=='uploading' for u in self.uploads.values()) or self.thread and self.thread.is_alive() or self.owner.download_thread and self.owner.download_thread.is_alive():
                error('model_busy','Finish or cancel the current model transfer first.',409)
            completed=job.get('completed_files',[]);remaining=0
            for file in job['review']['files']:
                saved=next((c for c in completed if c.get('path')==file.get('path') and c.get('source')==file.get('source') and c.get('filename')==file['filename'] and c.get('bytes')==file['bytes']),None)
                target=self.managed(entity)/saved['managed_name'] if saved and saved.get('managed_name') else None
                if target is not None and target.is_file() and not target.is_symlink() and target.stat().st_size==file['bytes']:
                    continue # The worker re-verifies the saved digest before reuse.
                if file['kind']=='local_file':
                    with local_file(file['path'],file['stat_identity']):pass
                if file['kind']!='cached_component':remaining+=file['bytes']
            self.storage_check(remaining)
            state='copying' if job['review']['files'][0]['kind'] in {'local_file','cached_component'} else 'downloading'
            self.current=entity;self.stop.clear();self._save(job,state=state,error=None,error_code=None,retry_count=job.get('retry_count',0)+1)
            self.thread=Thread(target=self._copy,args=(job,),name='model-import',daemon=True)
            try:self.thread.start()
            except RuntimeError:
                self._save(job,state='failed',error='The import worker could not restart. Your reviewed source and managed files are kept.');raise
            return self.view(job)
    def repair(self,entity,value):
        """Explicitly restore one missing managed component to its pinned hash.

        This is the existing import worker, not a relink or a new import. The
        original profile/revision and the source file are never rewritten.
        """
        self.owner.service.local_python._mutation();validate('personal_id',entity)
        if (type(value) is not dict or set(value)!={'operation_id','component_name','path'}
            or not isinstance(value['component_name'],str) or not isinstance(value['path'],str)):
            error('invalid_import_repair','Choose the missing component and its original local file.')
        operation_id(value['operation_id'])
        with self.owner.service.local_python.lock,self.owner.lock:
            job=self.jobs.get(entity)
            if job is None:error('missing_entity','Model import not found.',404)
            if job['state']=='deleted' or not job.get('profile'):error('import_repair_unavailable','Finish creating a pinned import profile before repairing its files.',409)
            previous=job.get('repair')
            if previous and previous['operation_id']==value['operation_id']:
                if previous['command_digest']!=digest(value):error('idempotency_conflict','This repair operation has different inputs.',409)
                return self.view(job)
            if job['state'] not in TERMINAL or any(u['state']=='uploading' for u in self.uploads.values()) or self.thread and self.thread.is_alive() or self.owner.download_thread and self.owner.download_thread.is_alive():
                error('model_busy','Finish or cancel the current model transfer first.',409)
            profile=job['profile'];component=next((c for c in profile.get('components',profile.get('files',[])) if c.get('name')==value['component_name']),None)
            if not component or component.get('import_id')!=entity or not component.get('sha256'):
                error('import_repair_unavailable','Only a missing file managed by this exact import can be repaired. Shared cache components use normal setup.',409)
            if any(r.loaded and r.loaded['profile_id']==profile['id'] or any(g.get('profile_id')==profile['id'] and not g.get('request_end_confirmed') for g in r.generations.values()) for r in self.owner._members()) or profile['id'] in getattr(getattr(self.owner,'qualifications',None),'active',{}):
                error('model_busy','Finish this model’s active work and unload it before repairing its files.',409)
            tasks=getattr(self.owner.service,'task_models',None);setup=getattr(self.owner.service,'task_setup',None)
            if (tasks and any(r.get('profile_id')==profile['id'] for r in tasks.unfinished())
                or setup and setup.current and setup.current.get('profile_id')==profile['id'] and not setup.current.get('end_confirmed')):
                error('model_busy','Finish this model’s task or setup before repairing its files.',409)
            target=self.owner._artifact(component)
            if target.exists() or target.is_symlink():error('import_repair_target_exists','This managed file already exists. No file was replaced. Review or remove the damaged managed copy explicitly.',409)
            with local_file(value['path'],allowed_suffixes={Path(component['name']).suffix.lower()}) as (source,stamp):
                if int(stamp['bytes'])!=component['bytes']:error('import_repair_mismatch','The selected file has a different size from the pinned component.',409)
            self.storage_check(component['bytes'])
            repair={**deepcopy(value),'command_digest':digest(value),'stat_identity':stamp,'state':'copying'}
            if previous and previous.get('partial_identity'):repair['previous_partial_identity']=previous['partial_identity']
            self.current=entity;self.stop.clear();self._save(job,state='copying',completed_bytes=0,total_bytes=component['bytes'],error=None,error_code=None,repair=repair)
            self.thread=Thread(target=self._repair,args=(job,deepcopy(component)),name='model-import',daemon=True)
            try:self.thread.start()
            except RuntimeError:
                self._save(job,state='failed',error='The import repair worker could not start. All source files are kept.');raise
            return self.view(job)
    def _repair(self,job,component):
        target=self.owner._artifact(component);partial=target.with_suffix(target.suffix+'.repair');owned=None
        try:
            os.close(safe_directory(self.managed(job['id'])))
            with (self.owner.cache/'download.lock').open('a') as transfer,(self.owner.cache/('import-'+job['id']+'.lease')).open('a') as lease:
                fcntl.flock(transfer,fcntl.LOCK_EX);fcntl.flock(lease,fcntl.LOCK_EX)
                previous=job['repair'].get('previous_partial_identity')
                if partial.exists() or partial.is_symlink():
                    info=partial.lstat()
                    if not previous or not stat.S_ISREG(info.st_mode) or str(info.st_dev)!=previous['device'] or str(info.st_ino)!=previous['inode']:
                        error('import_managed_changed','An unrecognized partial repair file was retained. No file was replaced.',409)
                    partial.unlink()
                h=hashlib.sha256();count=0;last=0
                with local_file(job['repair']['path'],job['repair']['stat_identity'],allowed_suffixes={Path(component['name']).suffix.lower()}) as (source,stamp),partial.open('xb') as out:
                    owned=identity(os.fstat(out.fileno()));job['repair']['partial_identity']=owned;self._save(job)
                    while chunk:=source.read(1<<20):
                        if self.stop.is_set():break
                        out.write(chunk);h.update(chunk);count+=len(chunk)
                        if time.monotonic()-last>.2:self._save(job,completed_bytes=count);last=time.monotonic()
                    out.flush();os.fsync(out.fileno())
                    if identity(os.fstat(source.fileno()))!=stamp:error('import_source_changed','The selected file changed during repair. The managed file was not replaced.',409)
                if self.stop.is_set():
                    job['repair']['state']='cancelled';self._save(job,state='cancelled',error='File repair cancelled. Source files are kept.');return
                if count!=component['bytes'] or h.hexdigest()!=component['sha256']:
                    error('import_repair_mismatch','The selected file does not match the pinned component hash. The managed file was not replaced.',409)
                staged=partial.lstat()
                if not stat.S_ISREG(staged.st_mode) or str(staged.st_dev)!=owned['device'] or str(staged.st_ino)!=owned['inode'] or staged.st_size!=count:
                    error('import_managed_changed','The repair staging file changed. No model was approved.',409)
                # link() publishes without ever replacing a concurrently created
                # target; the temporary name is removed only after publication.
                os.link(partial,target,follow_symlinks=False)
                published=target.lstat()
                if not stat.S_ISREG(published.st_mode) or (published.st_dev,published.st_ino,published.st_size)!=(staged.st_dev,staged.st_ino,staged.st_size):
                    error('import_managed_changed','The published repair file changed. No model was approved.',409)
                with self.owner.lock:
                    data={**self.owner.models.get(job['profile']['id'],{}),'profile_id':job['profile']['id'],'state':'needs_setup','hash_verified':False,'error':'The missing file was restored to its pinned identity. Set up and verify the runtime before use.'}
                    self.owner.models[data['profile_id']]=data;write_json(self.owner.root/('model-'+data['profile_id']+'.json'),data)
                    job['repair']['state']='succeeded';self._save(job,state='ready',completed_bytes=count,error=None,error_code=None)
        except (OSError,ModelError,PythonFailure) as exc:
            job['repair']['state']='failed';self._save(job,state='failed',error_code=getattr(exc,'code','import_repair_failed'),error=getattr(exc,'public_message','File repair could not finish. Source files are kept; no existing managed file was replaced.'))
        finally:
            if owned is not None and partial.exists() and not partial.is_symlink():
                info=partial.lstat()
                if str(info.st_dev)==owned['device'] and str(info.st_ino)==owned['inode'] and stat.S_ISREG(info.st_mode):partial.unlink()
    def cancel(self,entity):
        self.owner.service.local_python._mutation();job=self.get(entity)
        if job['state'] not in TERMINAL and entity==self.current:self._interrupt()
        return self.get(entity)
    def delete(self,entity,value):
        self.owner.service.local_python._mutation()
        if type(value) is not dict or set(value)!={'operation_id','delete_managed_files','consent'} or value['delete_managed_files'] is not True or value['consent'] is not True:
            error('consent_required','Confirm removal of only this import’s managed files.',403)
        operation_id(value['operation_id'])
        with self.owner.service.local_python.lock,self.owner.lock:
            saved=self.jobs.get(entity)
            if saved is None:error('missing_entity','Model import not found.',404)
            if saved['state']=='deleted':return deepcopy(saved)
            if saved['state'] not in TERMINAL:error('model_busy','Cancel or finish this import before removing it.',409)
            profile_id='import-'+entity;service=self.owner.service
            if (any(r.loaded and r.loaded['profile_id']==profile_id for r in self.owner._members())
                or any(g['profile_id']==profile_id and not g.get('request_end_confirmed') for r in self.owner._members() for g in r.generations.values())
                or profile_id in self.owner.agent_models.values()
                or any(profile_id in f.get('model_access',{}).get('profiles',[]) for f in service.local_python.list('solutions') if f['state']=='approved')
                or any(r['profile']==profile_id for r in list(getattr(getattr(service,'model_api',None),'requests',{}).values()))):
                error('model_busy','Unload this model and finish/revoke its active or approved Function/Agent references first.',409)
            directory=self.managed(entity);lease=self.owner.cache/('import-'+entity+'.lease')
            with lease.open('a') as handle,(self.owner.cache/'download.lock').open('a') as transfer:
                try:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(transfer,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:error('model_busy','Another local service or transfer is using this import.',409)
                deleted=0
                if directory.exists():
                    known={'weights.onnx','weights.safetensors','weights.pt','weights.bin','weights.ckpt','weights.gguf','projector.gguf','chat.jinja','weights.gguf.part','weights.gguf.part.json','projector.gguf.part','projector.gguf.part.json'}
                    known|={c['name'] for c in saved.get('profile',{}).get('components',[]) if c.get('import_id')==entity}
                    if saved.get('repair') and saved['repair'].get('component_name'):
                        known.add(saved['repair']['component_name']+'.repair')
                    for f in saved['review']['files']:
                        name=f.get('managed_name','')
                        if re.fullmatch(r'weights-[0-9]{5}-of-[0-9]{5}\.gguf',name):known.update({name,name+'.part',name+'.part.json'})
                    if any(p.name not in known or not stat.S_ISREG(p.lstat().st_mode) for p in directory.iterdir()):
                        error('import_cache_invalid','Unexpected files in this import directory; no files were removed.')
                    for path in directory.iterdir():deleted+=path.stat().st_size;path.unlink()
                    directory.rmdir()
                if saved.get('profile'):saved['profile']['deleted']=True
                self.owner.selected=[p for p in self.owner.selected if p!=profile_id];write_json(self.owner.root/'selection.json',self.owner.selected)
                self.owner.models[profile_id]={'profile_id':profile_id,'state':'deleted','hash_verified':False}
                write_json(self.owner.root/('model-'+profile_id+'.json'),self.owner.models[profile_id])
                self._save(saved,state='deleted',deleted_bytes=deleted);return deepcopy(saved)
    def _interrupt(self):
        self.stop.set()
        channel=self.transfer;response=channel.response if channel else None
        if response:
            try:response.socket.shutdown(socket.SHUT_RDWR)
            except OSError:pass
    def close(self):
        self._interrupt()
        if self.thread:self.thread.join(8)
        if self.thread and self.thread.is_alive():raise RuntimeError('Model import cleanup did not finish')
