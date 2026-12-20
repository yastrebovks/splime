"""Stdlib Function facade for selected input files and explicit owned outputs."""
import hashlib
import json
import os
from pathlib import Path
import stat
from uuid import uuid4

PREFIX='artifact-output:'


class ArtifactClient:
    def __init__(self,context):
        self.context=context or {};self.inputs=self.context.get('inputs',{})
        self.root=Path(self.context['directory']) if context else None
        self.records={}
    def open(self,ref,mode='rb',*,encoding='utf-8'):
        if mode not in {'rb','r'}:raise ValueError('Selected artifacts are read-only.')
        item=self.inputs.get(str(ref))
        if item is None:raise ValueError('This artifact is outside the selected Function inputs.')
        path=Path(item['path']);fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size!=item['bytes'] or [info.st_dev,info.st_ino,info.st_mtime_ns]!=item['identity']:raise ValueError('The selected artifact changed.')
            return os.fdopen(fd,mode,**({'encoding':encoding} if mode=='r' else {}))
        except BaseException:os.close(fd);raise
    def metadata(self,ref):
        item=self.inputs.get(str(ref))
        if item is None:raise ValueError('This artifact is outside the selected Function inputs.')
        return {key:value for key,value in item.items() if key not in {'path','identity'}}
    def rows(self,ref,options=None):
        """Iterate full CSV/XLSX/XLSM records; options are explicit Function inputs."""
        import runpy
        adapter=runpy.run_path(str(Path(__file__).with_name('artifact_tables.py')))
        return adapter['table_rows'](self,ref,{} if options is None else options)
    def table(self,ref):
        """Validate every row and retain the same scoped source, never a preview or a host path."""
        for _ in self.rows(ref):pass
        return ref
    def inspect(self,ref,options=None):
        """Bounded schema/sample; use rows/open on this same ref for full analysis."""
        import runpy
        adapter=runpy.run_path(str(Path(__file__).with_name('artifact_preview.py')))
        checked=adapter['checked_options'](options)
        metadata=self.metadata(ref)
        with self.open(ref,'rb') as stream:
            result=adapter['compact_preview'](adapter['file_preview'](stream,metadata,checked),maximum_bytes=6144)
        return {**result,'artifact_ref':ref,'filename':metadata.get('filename'),'bytes':metadata['bytes'],'is_preview':True,'source_unchanged':True}
    def output(self,name):
        if self.root is None:raise ValueError('Artifact outputs are unavailable in this execution environment.')
        if not isinstance(name,str) or not name or len(name)>255 or Path(name).name!=name or '\\' in name or name in {'.','..'} or any(ord(c)<32 for c in name):raise ValueError('Choose one output filename, without a directory.')
        return self.root/'outputs'/name
    def publish(self,path):
        if self.root is None:raise ValueError('Artifact outputs are unavailable in this execution environment.')
        path=Path(path);root=(self.root/'outputs').resolve()
        original=path if path.is_absolute() else Path.cwd()/path
        try:relative=original.relative_to(root)
        except ValueError:raise ValueError('Publish a file created with client.artifacts.output(name), inside this task’s output directory.') from None
        if not relative.parts or '.published' in relative.parts or any((root.joinpath(*relative.parts[:i])).is_symlink() for i in range(1,len(relative.parts)+1)):
            raise ValueError('Output links and internal published files cannot be published.')
        fd=os.open(original,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        entity=str(uuid4());target=root/'.published'/entity
        digest=hashlib.sha256();count=0
        try:
            before=os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_size>self.context['max_file_bytes']:raise ValueError('Choose a regular output file within the configured file size limit.')
            with os.fdopen(fd,'rb') as incoming,target.open('xb') as outgoing:
                fd=None
                while raw:=incoming.read(1<<20):
                    count+=len(raw)
                    if count>self.context['max_file_bytes']:raise ValueError('The output exceeds the configured file size limit.')
                    digest.update(raw);outgoing.write(raw)
                after=os.fstat(incoming.fileno())
            if (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns) or count!=before.st_size:raise ValueError('The output changed while it was being published.')
            target.chmod(0o400)
            token=PREFIX+entity
            record=dict(name=original.name,filename=entity,bytes=count,sha256=digest.hexdigest())
            records={**self.records,token:record};raw=json.dumps(records,ensure_ascii=False,allow_nan=False).encode()
            if len(raw)>262144:raise ValueError('The output manifest exceeds the 256 KiB metadata limit.')
            temporary=self.root/'artifact-manifest.tmp';temporary.write_bytes(raw);temporary.replace(self.root/'artifact-manifest.json')
            self.records=records
            return token
        finally:
            if fd is not None:os.close(fd)
