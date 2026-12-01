"""Bounded data-only GGUF metadata identity, without loading tensors or code."""
import hashlib
import os
import re
import math
import struct
from typing import Any
from .model_catalog import ModelError
from .validation import digest

# Production full-file metadata inspection. Research prefix4MiB contract is unchanged.
METADATA_BOUND = 16 << 20
SCALARS = {0:'B',1:'b',2:'H',3:'h',4:'I',5:'i',6:'f',7:'B',10:'Q',11:'q',12:'d'}


def gguf(reader: Any, *, imported=False, projector=False, features=False) -> dict[str, Any]:
    count = 0
    def read(n: int) -> bytes:
        nonlocal count
        if type(n) is not int or not 0 <= n <= METADATA_BOUND-count:
            raise ModelError('gguf_metadata_limit')
        b=reader.read(n);count+=len(b)
        if len(b)!=n:raise ModelError('gguf_metadata_truncated')
        return b
    def num(t: str) -> Any:return struct.unpack('<'+t,read(struct.calcsize(t)))[0]
    def string(cap: int) -> tuple[str,bytes]:
        n=num('Q')
        if n>cap:raise ModelError('gguf_metadata_limit')
        b=read(n)
        try:return b.decode('utf-8'),struct.pack('<Q',n)+b
        except UnicodeError:raise ModelError('gguf_metadata_invalid') from None
    if read(4)!=b'GGUF' or num('I')!=3:raise ModelError('gguf_version_unsupported')
    tensors,items=num('Q'),num('Q')
    if not 1<=tensors<=16384 or not 1<=items<=512:raise ModelError('gguf_metadata_limit')
    rows={};values={}
    def scalar(typ: int) -> tuple[Any,bytes]:
        if typ==8:return string(1<<20)
        if typ not in SCALARS:raise ModelError('gguf_metadata_invalid')
        b=read(struct.calcsize(SCALARS[typ]));v=struct.unpack('<'+SCALARS[typ],b)[0]
        if typ==7 and v not in (0,1):raise ModelError('gguf_metadata_invalid')
        return v,b
    for _ in range(items):
        key,_=string(256);typ=num('I');start=count;h=hashlib.sha256();value=None;elements=None
        if not key or key in rows or not all(32<ord(c)<127 for c in key):raise ModelError('gguf_metadata_invalid')
        if typ==9:
            kind=num('I');elements=num('Q');h.update(struct.pack('<IQ',kind,elements))
            if not 0<=elements<=262144 or kind==9:raise ModelError('gguf_metadata_limit')
            for _ in range(elements):
                _,b=scalar(kind);h.update(b)
        else:
            value,b=scalar(typ);h.update(b)
        rows[key]={'type':typ,'offset':start,'bytes':count-start,'sha256':h.hexdigest(),'array_count':elements,
                   'value':value if not isinstance(value,str) or len(value)<16384 else None}
        values[key]=value
    arch=values.get('general.architecture')
    if imported:
        if (not isinstance(arch,str) or re.fullmatch('[a-z][a-z0-9_.-]{0,63}',arch) is None
            or not projector and ('tokenizer.ggml.tokens' not in rows
                or type(values.get(arch+'.context_length')) is not int or values[arch+'.context_length']<=0)):
            raise ModelError('gguf_identity_unavailable')
        if type(values.get('split.count',1)) is not int or values.get('split.count',1)!=1:raise ModelError('gguf_split_unsupported')
        if any(type(v) is float and not math.isfinite(v) or type(v) is int and abs(v)>9007199254740991 for v in values.values()):
            raise ModelError('gguf_metadata_invalid')
        template=values.get('tokenizer.chat_template')
        if template is not None and (not isinstance(template,str) or not template):raise ModelError('gguf_metadata_invalid')
    elif arch not in ('qwen2','llama') or 'tokenizer.chat_template' not in rows or 'tokenizer.ggml.tokens' not in rows or not isinstance(values.get(arch+'.context_length'),int):
        raise ModelError('gguf_identity_unavailable')
    tokenizer={k:{x:v[x] for x in ('type','bytes','sha256')} for k,v in rows.items() if k.startswith('tokenizer.') and k!='tokenizer.chat_template'}
    result=dict(format='gguf-metadata-v1',architecture=arch,context_tokens=values.get(arch+'.context_length'),tensor_count=tensors,
                metadata=rows,metadata_bytes=count,metadata_digest=digest(rows),tokenizer_digest=digest(tokenizer),template_digest=rows.get('tokenizer.chat_template',{}).get('sha256'),
                tensor_integrity='covered_by_whole_file_sha_only',runtime_self_test='NOT_RUN')
    if imported:
        keys=['general.name','general.license','general.file_type','general.quantized_by','general.size_label',
              arch+'.block_count',arch+'.embedding_length',arch+'.attention.head_count',arch+'.attention.head_count_kv',
              arch+'.attention.key_length',arch+'.attention.value_length']
        result['facts']={k:values[k] for k in keys if k in values and isinstance(values[k],(str,int,float,bool))}
        if any(isinstance(v,str) and len(v)>16384 for v in result['facts'].values()):raise ModelError('gguf_metadata_limit')
        result['template_source']='embedded' if 'tokenizer.chat_template' in rows else 'Not provided'
    if features:result['thinking_supported']=isinstance(values.get('tokenizer.chat_template'),str) and 'enable_thinking' in values['tokenizer.chat_template']
    return result


def verify_embedded(files: Any, technical: dict[str, Any]) -> None:
    expected=technical.get('embedded_metadata')
    if not expected:return
    from .model_archive import owned_file
    with owned_file(files,'bytes',expected['weights_sha256'],os.O_RDONLY) as reader:actual=gguf(reader)
    if any(actual[k]!=expected[k] for k in ('format','tokenizer_digest','template_digest','metadata_digest')):
        raise ModelError('gguf_identity_mismatch')
